# @file: backend/drivers/lora_link.py
# @brief: Reliable CH32 LoRa LRMP byte-stream link driver (9600bps E22/CH340)
# @exports: FrameType, Frame, SerialTransport, LoraLink, LinkError, OpenError, LinkStats, resolve_serial_port
"""Reliable LoRa byte-stream link for the E22-900T22U UART interface.

The wire format is the LRMP management-channel subset. The transport interface is
deliberately small (``read(size, timeout)`` and ``write(bytes)``), so in-app
bridges or offline diagnostics can swap transports cleanly.
"""

from __future__ import annotations

import argparse
import dataclasses
import ipaddress
import logging
import random
import struct
import sys
import threading
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Callable, List, Optional


LOGGER = logging.getLogger(__name__)

VERSION = 1
FLAGS_NONE = 0
MAX_DATA_PAYLOAD = 64
FAST_DATA_PAYLOAD = 192
FAST_HELLO = b"FT1\x00\xc0"
FAST_TURNAROUND = 0.1
FAST_IDLE_POLL = 0.25
FAST_MIN_RTO = 4.0
DEFAULT_RTO = 2.0
DEFAULT_MAX_RETRIES = 5
SERIAL_BAUD = 9600
ACK_TURNAROUND_SECONDS = 0.1
_HEADER = struct.Struct(">BBHIIH")
_CRC = struct.Struct(">H")
_MIN_FRAME_SIZE = _HEADER.size + _CRC.size
_MAX_PAYLOAD_SIZE = 0xFFFF
_MAX_FRAME_SIZE = _MIN_FRAME_SIZE + _MAX_PAYLOAD_SIZE
# Includes the possible empty COBS block after an 0xFF block.
_MAX_COBS_SIZE = _MAX_FRAME_SIZE + (_MAX_FRAME_SIZE // 254) + 2
_STREAM_OFFSET_LIMIT = 0xFFFFFFFF


class FrameType(IntEnum):
    HELLO = 1
    HELLO_ACK = 2
    PING = 3
    PONG = 4
    OPEN = 5
    OPEN_ACK = 6
    DATA = 7
    ACK = 8
    CLOSE = 9
    RST = 10
    LOG = 11
    POLL = 12
    EMPTY = 13


class LinkError(Exception):
    """Base class for link and protocol failures."""


class ProtocolError(LinkError, ValueError):
    """A decoded frame or API argument violates this protocol subset."""


class CobsError(ProtocolError):
    """Invalid COBS input."""


class CrcError(ProtocolError):
    """A decoded frame has an invalid CRC."""


class LinkTimeoutError(LinkError):
    """An operation exceeded its optional overall timeout."""


class RetryExhausted(LinkError):
    """A reliable frame used its initial transmission and all retries."""

    def __init__(self, operation: str, attempts: int):
        self.operation = operation
        self.attempts = attempts
        super().__init__(
            "{} was not acknowledged after {} transmissions".format(
                operation, attempts
            )
        )


class OpenError(LinkError):
    """The peer rejected an OPEN request."""

    def __init__(self, status: int):
        self.status = status
        reasons = {
            1: "invalid target",
            2: "TCP busy",
            3: "ARP resolution timeout",
            4: "TCP SYN handshake timeout",
            5: "connection refused",
            6: "connection reset",
            7: "TCP retransmission timeout",
        }
        super().__init__(
            "OPEN failed with peer status {} ({})".format(
                status, reasons.get(status, "unknown peer error")
            )
        )


class LinkClosedError(LinkError):
    """The local link is closed."""


class LinkIOError(LinkError):
    """The underlying byte transport failed."""


class LinkResetError(LinkError):
    """The peer sent RST or a fatal stream error occurred."""


@dataclass(frozen=True)
class Frame:
    kind: FrameType
    session: int = 0
    seq: int = 0
    ack: int = 0
    payload: bytes = b""
    flags: int = FLAGS_NONE
    version: int = VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", FrameType(self.kind))
        object.__setattr__(self, "payload", bytes(self.payload))
        for name, maximum in (
            ("session", 0xFFFF),
            ("seq", 0xFFFFFFFF),
            ("ack", 0xFFFFFFFF),
            ("flags", 0xFF),
        ):
            value = getattr(self, name)
            if not 0 <= value <= maximum:
                raise ProtocolError("{} is outside its wire range".format(name))
        if not 0 <= self.version <= 0x0F:
            raise ProtocolError("version is outside its wire range")
        if len(self.payload) > _MAX_PAYLOAD_SIZE:
            raise ProtocolError("payload exceeds the 16-bit LEN field")


def crc16_ccitt_false(data: bytes, initial: int = 0xFFFF) -> int:
    """Return CRC-16/CCITT-FALSE (poly=0x1021, init=0xFFFF, xorout=0)."""

    crc = initial & 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def cobs_encode(data: bytes) -> bytes:
    """Encode bytes with COBS, without the trailing 0x00 delimiter."""

    data = bytes(data)
    output = bytearray(1)
    code_index = 0
    code = 1
    for byte in data:
        if byte == 0:
            output[code_index] = code
            code_index = len(output)
            output.append(0)
            code = 1
            continue
        output.append(byte)
        code += 1
        if code == 0xFF:
            output[code_index] = code
            code_index = len(output)
            output.append(0)
            code = 1
    output[code_index] = code
    return bytes(output)


def cobs_decode(data: bytes) -> bytes:
    """Decode one COBS packet; the input must not contain its delimiter."""

    data = bytes(data)
    if not data:
        raise CobsError("empty COBS packet")
    output = bytearray()
    index = 0
    while index < len(data):
        code = data[index]
        index += 1
        if code == 0:
            raise CobsError("zero inside COBS packet")
        end = index + code - 1
        if end > len(data):
            raise CobsError("truncated COBS block")
        output.extend(data[index:end])
        index = end
        if code != 0xFF and index < len(data):
            output.append(0)
    return bytes(output)


def encode_frame(frame: Frame) -> bytes:
    """Encode a complete decoded frame, including its big-endian CRC16."""

    ver_type = ((frame.version & 0x0F) << 4) | int(frame.kind)
    header_and_payload = _HEADER.pack(
        ver_type,
        frame.flags,
        frame.session,
        frame.seq,
        frame.ack,
        len(frame.payload),
    ) + frame.payload
    return header_and_payload + _CRC.pack(crc16_ccitt_false(header_and_payload))


def decode_frame(data: bytes) -> Frame:
    """Validate and decode one complete, non-COBS frame."""

    data = bytes(data)
    if len(data) < _MIN_FRAME_SIZE:
        raise ProtocolError("frame is shorter than the fixed header and CRC")
    expected_crc = _CRC.unpack(data[-2:])[0]
    actual_crc = crc16_ccitt_false(data[:-2])
    if expected_crc != actual_crc:
        raise CrcError(
            "CRC mismatch: received 0x{:04X}, calculated 0x{:04X}".format(
                expected_crc, actual_crc
            )
        )
    ver_type, flags, session, seq, ack, length = _HEADER.unpack(
        data[: _HEADER.size]
    )
    version = ver_type >> 4
    if version != VERSION:
        raise ProtocolError("unsupported protocol version {}".format(version))
    if flags != FLAGS_NONE:
        raise ProtocolError("reserved FLAGS must be zero in version 1")
    if len(data) != _MIN_FRAME_SIZE + length:
        raise ProtocolError(
            "LEN says {} payload bytes, frame contains {}".format(
                length, len(data) - _MIN_FRAME_SIZE
            )
        )
    try:
        kind = FrameType(ver_type & 0x0F)
    except ValueError as exc:
        raise ProtocolError("unknown frame type") from exc
    payload = data[_HEADER.size : _HEADER.size + length]
    return Frame(kind, session, seq, ack, payload, flags, version)


def encode_wire(frame: Frame) -> bytes:
    """Encode a frame for UART: COBS followed by one 0x00 delimiter."""

    return cobs_encode(encode_frame(frame)) + b"\x00"


class FrameDecoder:
    """Incremental COBS/frame decoder supporting arbitrary UART fragmentation."""

    def __init__(self, on_error: Optional[Callable[[str], None]] = None):
        self._buffer = bytearray()
        self._dropping_until_delimiter = False
        self._on_error = on_error

    def reset(self) -> None:
        self._buffer.clear()
        self._dropping_until_delimiter = False

    def _error(self, category: str) -> None:
        if self._on_error is not None:
            self._on_error(category)

    def feed(self, data: bytes) -> List[Frame]:
        """Consume arbitrary bytes and return every newly completed valid frame.

        Bad COBS, CRC, version, flags, and lengths are isolated to their current
        0x00-delimited packet. Decoding resumes at the next delimiter.
        """

        self._buffer.extend(data)
        frames: List[Frame] = []
        while True:
            delimiter = self._buffer.find(b"\x00")
            if delimiter < 0:
                if len(self._buffer) > _MAX_COBS_SIZE:
                    self._buffer.clear()
                    self._dropping_until_delimiter = True
                    self._error("overflow")
                break
            packet = bytes(self._buffer[:delimiter])
            del self._buffer[: delimiter + 1]
            if self._dropping_until_delimiter:
                self._dropping_until_delimiter = False
                continue
            if not packet:
                continue
            if len(packet) > _MAX_COBS_SIZE:
                self._error("overflow")
                continue
            try:
                decoded = cobs_decode(packet)
                if len(decoded) > _MAX_FRAME_SIZE:
                    self._error("overflow")
                    continue
                frames.append(decode_frame(decoded))
            except CrcError:
                self._error("crc")
            except CobsError:
                self._error("cobs")
            except (ProtocolError, ValueError):
                self._error("malformed")
        return frames


class SerialTransport:
    """Small pyserial adapter used by :class:`LoraLink`."""

    def __init__(self, serial_object):
        self._serial = serial_object

    @classmethod
    def open(cls, port: str, baud: int = SERIAL_BAUD) -> "SerialTransport":
        try:
            import serial
        except ImportError as exc:
            raise LinkIOError(
                "pyserial is required; run: python -m pip install pyserial"
            ) from exc
        try:
            serial_object = serial.Serial()
            serial_object.port = port
            serial_object.baudrate = baud
            serial_object.bytesize = serial.EIGHTBITS
            serial_object.parity = serial.PARITY_NONE
            serial_object.stopbits = serial.STOPBITS_ONE
            serial_object.xonxoff = False
            serial_object.rtscts = False
            serial_object.dsrdtr = False
            serial_object.dtr = False
            serial_object.rts = False
            serial_object.timeout = 0.05
            serial_object.write_timeout = 2.0
            serial_object.open()
            return cls(serial_object)
        except (OSError, serial.SerialException) as exc:
            raise LinkIOError("cannot open {} at {} 8N1: {}".format(port, baud, exc)) from exc

    def read(self, size: int, timeout: float) -> bytes:
        if size <= 0:
            return b""
        self._serial.timeout = timeout
        first = self._serial.read(1)
        if not first:
            return first
        available = min(size - 1, self._serial.in_waiting)
        if available <= 0:
            return first
        self._serial.timeout = 0
        return first + self._serial.read(available)

    def write(self, data: bytes) -> int:
        written = self._serial.write(data)
        self._serial.flush()
        return written

    def close(self) -> None:
        if self._serial.is_open:
            self._serial.close()


def resolve_serial_port(requested: Optional[str]) -> str:
    """Return the requested port, or auto-select exactly one CH340."""

    if requested:
        return requested
    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise LinkIOError(
            "pyserial is required; run: python -m pip install pyserial"
        ) from exc
    matches = [
        port.device
        for port in list_ports.comports()
        if port.vid == 0x1A86 and port.pid == 0x7523
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise LinkIOError("no CH340 (VID:PID=1A86:7523) found; specify --port")
    raise LinkIOError(
        "multiple CH340 devices found ({}); specify --port".format(
            ", ".join(matches)
        )
    )


@dataclass
class LinkStats:
    tx_frames: int = 0
    rx_frames: int = 0
    tx_wire_bytes: int = 0
    rx_wire_bytes: int = 0
    tx_data_frames: int = 0
    rx_data_frames: int = 0
    tx_data_bytes: int = 0
    rx_data_bytes: int = 0
    retransmissions: int = 0
    acks_sent: int = 0
    duplicate_data: int = 0
    duplicate_acks: int = 0
    unexpected_acks: int = 0
    out_of_order: int = 0
    old_session: int = 0
    crc_errors: int = 0
    cobs_errors: int = 0
    malformed_frames: int = 0
    frame_overflows: int = 0
    protocol_errors: int = 0
    retry_exhaustions: int = 0
    io_errors: int = 0
    logs_received: int = 0


@dataclass
class _Pending:
    operation: str
    frame: Frame
    expected_ack: Optional[int] = None
    expected_payload: Optional[bytes] = None
    attempts: int = 0
    deadline: float = 0.0
    done: bool = False
    result: object = None
    error: Optional[BaseException] = None


class LoraLink:
    """Single-session reliable LoRa stream, with optional negotiated fast turns."""

    def __init__(
        self,
        transport,
        session: Optional[int] = None,
        rto: float = DEFAULT_RTO,
        max_retries: int = DEFAULT_MAX_RETRIES,
        on_log: Optional[Callable[[str], None]] = None,
        clock: Callable[[], float] = time.monotonic,
        data_yield: float = 0.0,
        fast_link: bool = False,
    ):
        if rto <= 0:
            raise ValueError("rto must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if data_yield < 0:
            raise ValueError("data_yield must be non-negative")
        if session is None:
            session = random.SystemRandom().randint(1, 0xFFFF)
        if not 0 <= session <= 0xFFFF:
            raise ValueError("session must fit in 16 bits")
        self._transport = transport
        self._session = session
        self._rto = float(rto)
        self._max_retries = int(max_retries)
        self._on_log = on_log
        self._clock = clock
        self._data_yield = float(data_yield)
        self._fast_requested = bool(fast_link)
        self._fast_mode = False
        self._payload_limit = MAX_DATA_PAYLOAD
        self._stream_open = False
        self._poll_pending: Optional[_Pending] = None
        self._poll_seq = 0
        self._poll_not_before = 0.0
        self._fast_close_pending = False
        self._data_not_before = 0.0
        self._ack_pending = False
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._write_lock = threading.Lock()
        self._ack_lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._decoder = FrameDecoder(self._on_decode_error)
        self._stats = LinkStats()
        self._pending: Optional[_Pending] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._closed = False
        self._established = False
        self._rx_buffer = bytearray()
        self._rx_next = 0
        self._tx_next = 0
        self._peer_closed = False
        self._local_close_sent = False
        self._fatal_error: Optional[BaseException] = None

    @property
    def session(self) -> int:
        return self._session

    @property
    def established(self) -> bool:
        with self._lock:
            return self._established

    def stats(self) -> LinkStats:
        with self._lock:
            return dataclasses.replace(self._stats)

    @property
    def fast_mode(self) -> bool:
        return self._fast_mode

    @property
    def profile_description(self) -> str:
        if self._fast_mode:
            return "FAST: 192-byte DATA, PC-controlled turns, 0.1s turnaround"
        return "LEGACY: 64-byte DATA, {:.1f}s PC yield".format(self._data_yield)

    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise LinkClosedError("link has been closed")
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="lora-link-io", daemon=True
            )
            self._thread.start()

    def _on_decode_error(self, category: str) -> None:
        with self._condition:
            if category == "crc":
                self._stats.crc_errors += 1
            elif category == "cobs":
                self._stats.cobs_errors += 1
            elif category == "overflow":
                self._stats.frame_overflows += 1
            else:
                self._stats.malformed_frames += 1

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self._transport.read(4096, 0.05)
            except Exception as exc:
                if not self._stop.is_set():
                    with self._condition:
                        self._stats.io_errors += 1
                    self._fail(LinkIOError("serial read failed: {}".format(exc)))
                    self._stop.set()
                break
            if chunk:
                chunk = bytes(chunk)
                with self._condition:
                    self._stats.rx_wire_bytes += len(chunk)
                frames = self._decoder.feed(chunk)
                for frame in frames:
                    if self._stop.is_set():
                        break
                    with self._condition:
                        self._stats.rx_frames += 1
                    self._handle_frame(frame)
            self._service_retransmission()
            self._service_fast_poll()
            self._service_fast_close()
        with self._condition:
            self._condition.notify_all()

    def _write_frame(self, frame: Frame) -> None:
        wire = encode_wire(frame)
        try:
            with self._ack_lock, self._write_lock:
                written = self._transport.write(wire)
                if written is not None and written != len(wire):
                    raise LinkIOError(
                        "short transport write: {} of {} bytes".format(
                            written, len(wire)
                        )
                    )
        except Exception as exc:
            with self._condition:
                self._stats.io_errors += 1
            error = exc if isinstance(exc, LinkIOError) else LinkIOError(str(exc))
            self._fail(error)
            self._stop.set()
            raise error
        with self._condition:
            self._stats.tx_frames += 1
            self._stats.tx_wire_bytes += len(wire)
            if frame.kind == FrameType.DATA:
                self._stats.tx_data_frames += 1
            elif frame.kind == FrameType.ACK:
                self._stats.acks_sent += 1

    def _service_retransmission(self) -> None:
        with self._condition:
            pending = self._pending
            if pending is None or pending.done:
                return
            now = self._clock()
            if self._fast_mode and (
                self._poll_pending is not None
                or self._ack_pending
                or now < self._data_not_before
            ):
                return
            if pending.operation == "DATA" and (
                self._ack_pending or now < self._data_not_before
            ):
                return
            if now < pending.deadline:
                return
            if pending.attempts >= self._max_retries + 1:
                error = RetryExhausted(pending.operation, pending.attempts)
                pending.error = error
                pending.done = True
                if self._pending is pending:
                    self._pending = None
                self._stats.retry_exhaustions += 1
                if pending.operation == "DATA":
                    self._fatal_error = error
                self._condition.notify_all()
                return
            is_retransmission = pending.attempts > 0
            pending.attempts += 1
            retry_delay = self._rto
            if self._fast_mode and pending.operation == "DATA":
                retry_delay = max(retry_delay, FAST_MIN_RTO)
            if is_retransmission:
                backoff = min(1 << max(pending.attempts - 2, 0), 4)
                retry_delay *= backoff * random.uniform(0.75, 1.25)
                self._stats.retransmissions += 1
            pending.deadline = now + retry_delay
        try:
            self._write_frame(pending.frame)
        except LinkIOError:
            pass

    def _service_fast_poll(self) -> None:
        with self._condition:
            if (
                not self._fast_mode
                or not self._stream_open
                or self._closed
                or self._peer_closed
                or self._fatal_error
                or self._ack_pending
            ):
                return
            now = self._clock()
            poll = self._poll_pending
            if poll is None:
                if (
                    self._fast_close_pending
                    or self._pending is not None
                    or now < self._poll_not_before
                    or now < self._data_not_before
                ):
                    return
                if self._poll_seq == _STREAM_OFFSET_LIMIT:
                    self._fail(LinkError("poll offset exhausted; open a new session"))
                    return
                self._poll_seq += 1
                poll = _Pending(
                    "POLL",
                    Frame(
                        FrameType.POLL,
                        session=self._session,
                        seq=self._poll_seq,
                        ack=self._rx_next,
                    ),
                )
                self._poll_pending = poll
            if now < poll.deadline:
                return
            if poll.attempts >= self._max_retries + 1:
                self._stats.retry_exhaustions += 1
                self._fail(RetryExhausted("POLL", poll.attempts))
                return
            if poll.attempts:
                self._stats.retransmissions += 1
            poll.attempts += 1
            poll.deadline = now + max(self._rto, FAST_MIN_RTO)
            frame = dataclasses.replace(poll.frame, ack=self._rx_next)
        try:
            self._write_frame(frame)
        except LinkIOError:
            pass

    def _service_fast_close(self) -> None:
        with self._condition:
            if (
                not self._fast_close_pending
                or self._poll_pending is not None
                or self._ack_pending
                or self._clock() < self._data_not_before
            ):
                return
            self._fast_close_pending = False
            self._data_not_before = self._clock() + FAST_TURNAROUND
            frame = Frame(FrameType.CLOSE, session=self._session)
        try:
            self._write_frame(frame)
        except LinkIOError:
            pass

    def _request(
        self,
        operation: str,
        frame: Frame,
        timeout: Optional[float] = None,
        expected_ack: Optional[int] = None,
        expected_payload: Optional[bytes] = None,
    ) -> object:
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be positive or None")
        pending = _Pending(
            operation=operation,
            frame=frame,
            expected_ack=expected_ack,
            expected_payload=expected_payload,
        )
        with self._condition:
            if self._closed:
                raise LinkClosedError("link has been closed")
            if self._fatal_error is not None:
                raise self._fatal_error
            if self._pending is not None:
                raise LinkError("internal error: another reliable request is active")
            self._pending = pending
            self._condition.notify_all()
            deadline = None if timeout is None else self._clock() + timeout
        self._service_retransmission()
        with self._condition:
            while not pending.done:
                if self._closed:
                    raise LinkClosedError("link closed while waiting for " + operation)
                if deadline is None:
                    self._condition.wait(0.1)
                else:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        if self._pending is pending:
                            self._pending = None
                        error = LinkTimeoutError(operation + " timed out")
                        if operation == "DATA":
                            self._fatal_error = error
                        raise error
                    self._condition.wait(min(0.1, remaining))
            if pending.error is not None:
                raise pending.error
            return pending.result

    def _complete_pending(self, pending: _Pending, result: object = None) -> None:
        pending.result = result
        pending.done = True
        if self._pending is pending:
            self._pending = None
        self._condition.notify_all()

    def _fail(self, error: BaseException) -> None:
        with self._condition:
            self._fatal_error = error
            if self._pending is not None and not self._pending.done:
                self._pending.error = error
                self._pending.done = True
                self._pending = None
            self._condition.notify_all()

    def abort(self, error: Optional[BaseException] = None) -> None:
        """Wake blocking users and stop I/O after a local bridge failure."""

        self._fail(error or LinkIOError("link aborted"))
        self._stop.set()
        try:
            self._transport.close()
        except Exception:
            pass

    def _establish(self, session: int) -> None:
        self._session = session
        self._established = True
        self._rx_next = 0
        self._tx_next = 0
        self._rx_buffer.clear()
        self._peer_closed = False
        self._local_close_sent = False
        self._data_not_before = 0.0
        self._ack_pending = False
        self._fast_mode = False
        self._payload_limit = MAX_DATA_PAYLOAD
        self._stream_open = False
        self._poll_pending = None
        self._poll_seq = 0
        self._poll_not_before = 0.0
        self._fast_close_pending = False
        self._condition.notify_all()

    def _check_session(self, frame: Frame) -> bool:
        if not self._established or frame.session != self._session:
            self._stats.old_session += 1
            return False
        return True

    def _handle_ack_value(self, ack: int) -> None:
        pending = self._pending
        if pending is not None and pending.operation == "DATA" and not pending.done:
            if ack == pending.expected_ack:
                self._tx_next = ack
                self._stats.tx_data_bytes += len(pending.frame.payload)
                self._complete_pending(pending, ack)
            elif ack <= pending.frame.seq:
                self._stats.duplicate_acks += 1
            else:
                self._stats.unexpected_acks += 1
            return
        if ack <= self._tx_next:
            self._stats.duplicate_acks += 1
        else:
            self._stats.unexpected_acks += 1

    def _handle_frame(self, frame: Frame) -> None:
        reply: Optional[Frame] = None
        log_text: Optional[str] = None
        with self._condition:
            if frame.kind == FrameType.HELLO:
                if not self._established:
                    if not (
                        self._pending is not None
                        and self._pending.operation == "HELLO"
                    ):
                        self._establish(frame.session)
                        reply = Frame(FrameType.HELLO_ACK, session=frame.session)
                elif frame.session == self._session:
                    self._stats.duplicate_acks += 1
                    reply = Frame(FrameType.HELLO_ACK, session=frame.session)
                else:
                    self._stats.old_session += 1
            elif frame.kind == FrameType.HELLO_ACK:
                pending = self._pending
                if (
                    pending is not None
                    and pending.operation == "HELLO"
                    and frame.session == pending.frame.session
                ):
                    self._establish(frame.session)
                    if self._fast_requested and frame.payload == FAST_HELLO:
                        self._fast_mode = True
                        self._payload_limit = FAST_DATA_PAYLOAD
                    self._complete_pending(pending, frame.session)
                elif self._established and frame.session == self._session:
                    self._stats.duplicate_acks += 1
                else:
                    self._stats.old_session += 1
            elif not self._check_session(frame):
                return
            elif frame.kind == FrameType.PING:
                if (
                    len(frame.payload) == 8
                    and frame.payload.startswith(b"PING,")
                    and frame.payload[5:].isdigit()
                ):
                    reply = Frame(
                        FrameType.PONG,
                        session=frame.session,
                        payload=b"PONG," + frame.payload[5:],
                    )
                else:
                    self._stats.protocol_errors += 1
            elif frame.kind == FrameType.PONG:
                pending = self._pending
                if (
                    pending is not None
                    and pending.operation == "PING"
                    and frame.payload == pending.expected_payload
                ):
                    self._complete_pending(pending, frame.payload)
            elif frame.kind == FrameType.OPEN:
                reply = Frame(
                    FrameType.OPEN_ACK, session=frame.session, payload=b"\x01"
                )
            elif frame.kind == FrameType.OPEN_ACK:
                pending = self._pending
                if pending is not None and pending.operation == "OPEN":
                    if len(frame.payload) != 1:
                        pending.error = ProtocolError("OPEN_ACK payload must be one byte")
                        pending.done = True
                        self._pending = None
                        self._stats.protocol_errors += 1
                        self._condition.notify_all()
                    else:
                        status = frame.payload[0]
                        if status == 0:
                            self._stream_open = True
                            turnaround_at = self._clock() + FAST_TURNAROUND
                            self._poll_not_before = turnaround_at
                            self._data_not_before = max(
                                self._data_not_before, turnaround_at
                            )
                            self._complete_pending(pending, status)
                        else:
                            pending.error = OpenError(status)
                            pending.done = True
                            self._pending = None
                            self._condition.notify_all()
            elif frame.kind in (FrameType.DATA, FrameType.ACK):
                self._data_not_before = self._clock() + (
                    FAST_TURNAROUND if self._fast_mode else self._data_yield
                )
                if frame.kind == FrameType.DATA:
                    self._ack_pending = True
                self._handle_ack_value(frame.ack)
                if frame.kind == FrameType.DATA:
                    self._stats.rx_data_frames += 1
                    length = len(frame.payload)
                    if not 1 <= length <= self._payload_limit:
                        self._stats.protocol_errors += 1
                    elif frame.seq == self._rx_next:
                        end = frame.seq + length
                        if end > _STREAM_OFFSET_LIMIT:
                            self._stats.protocol_errors += 1
                        else:
                            self._rx_buffer.extend(frame.payload)
                            self._rx_next = end
                            self._stats.rx_data_bytes += length
                            self._condition.notify_all()
                    elif frame.seq < self._rx_next:
                        self._stats.duplicate_data += 1
                    else:
                        self._stats.out_of_order += 1
                    reply = Frame(
                        FrameType.ACK, session=frame.session, ack=self._rx_next
                    )
            elif frame.kind == FrameType.EMPTY:
                poll = self._poll_pending
                if (
                    self._fast_mode
                    and poll is not None
                    and frame.seq == poll.frame.seq
                    and not frame.payload
                ):
                    self._poll_pending = None
                    self._data_not_before = self._clock() + FAST_TURNAROUND
                    self._poll_not_before = self._clock() + FAST_IDLE_POLL
                    self._condition.notify_all()
            elif frame.kind == FrameType.CLOSE:
                if frame.payload:
                    reason = frame.payload.rstrip(b"\x00").decode("utf-8", "replace")
                    LOGGER.warning("CH32 CLOSE reason: %s", reason)
                self._peer_closed = True
                pending = self._pending
                if (
                    pending is not None
                    and pending.operation == "DATA"
                    and not pending.done
                ):
                    pending.error = LinkClosedError("peer closed while DATA was pending")
                    pending.done = True
                    self._pending = None
                self._condition.notify_all()
            elif frame.kind == FrameType.RST:
                try:
                    reason = frame.payload.decode("utf-8")
                except UnicodeDecodeError:
                    reason = ""
                error = LinkResetError("peer RST" + (": " + reason if reason else ""))
                self._peer_closed = True
                self._fatal_error = error
                if self._pending is not None and not self._pending.done:
                    self._pending.error = error
                    self._pending.done = True
                    self._pending = None
                self._condition.notify_all()
            elif frame.kind == FrameType.LOG:
                try:
                    log_text = frame.payload.decode("utf-8")
                except UnicodeDecodeError:
                    self._stats.protocol_errors += 1
                else:
                    self._stats.logs_received += 1
        if reply is not None:
            try:
                if reply.kind == FrameType.ACK:
                    with self._ack_lock:
                        time.sleep(ACK_TURNAROUND_SECONDS)
                        self._write_frame(reply)
                    with self._condition:
                        self._ack_pending = False
                        if self._fast_mode:
                            self._poll_pending = None
                            self._data_not_before = self._clock() + FAST_TURNAROUND
                        self._condition.notify_all()
                else:
                    self._write_frame(reply)
            except LinkIOError:
                pass
        if log_text is not None and self._on_log is not None:
            self._on_log(log_text)

    def _require_established(self) -> None:
        if not self._established:
            raise LinkError("HELLO session is not established")

    def handshake(self, timeout: Optional[float] = None) -> int:
        """Establish the single session with HELLO/HELLO_ACK."""

        self.start()
        with self._operation_lock:
            with self._condition:
                if self._established:
                    return self._session
                frame = Frame(
                    FrameType.HELLO,
                    session=self._session,
                    payload=FAST_HELLO if self._fast_requested else b"",
                )
            return int(self._request("HELLO", frame, timeout=timeout))

    def ping(self, index: int = 1, timeout: Optional[float] = None) -> bytes:
        """Send PING,nnn and return the matching PONG,nnn payload."""

        if not 0 <= index <= 999:
            raise ValueError("PING index must be in 0..999")
        with self._operation_lock:
            self._require_established()
            payload = "PING,{:03d}".format(index).encode("ascii")
            expected = "PONG,{:03d}".format(index).encode("ascii")
            frame = Frame(FrameType.PING, session=self._session, payload=payload)
            result = self._request(
                "PING", frame, timeout=timeout, expected_payload=expected
            )
            return bytes(result)

    def open_target(
        self, target_ip: str, target_port: int = 22, timeout: Optional[float] = None
    ) -> None:
        """Open one TCP association through the CH32 peer."""

        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be positive or None")
        try:
            packed_ip = ipaddress.IPv4Address(target_ip).packed
        except ipaddress.AddressValueError as exc:
            raise ValueError("target_ip must be a literal IPv4 address") from exc
        if not 1 <= target_port <= 65535:
            raise ValueError("target_port must be in 1..65535")
        if not self.established:
            self.handshake(timeout=timeout)
        with self._operation_lock:
            self._require_established()
            frame = Frame(
                FrameType.OPEN,
                session=self._session,
                payload=packed_ip + struct.pack(">H", target_port),
            )
            deadline = None if timeout is None else self._clock() + timeout
            for attempt in range(2):
                remaining = None if deadline is None else deadline - self._clock()
                if remaining is not None and remaining <= 0:
                    raise LinkTimeoutError("OPEN timed out")
                try:
                    self._request("OPEN", frame, timeout=remaining)
                    return
                except OpenError as exc:
                    if exc.status != 4 or attempt:
                        raise
                    LOGGER.warning("G1 TCP SYN timed out; retrying once with a new TCP connection")
                    self._stop.wait(FAST_TURNAROUND)

    def send(self, data: bytes, timeout: Optional[float] = None) -> int:
        """Reliably send ordered chunks using the negotiated payload limit."""

        data = bytes(data)
        if not data:
            return 0
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be positive or None")
        deadline = None if timeout is None else self._clock() + timeout
        with self._operation_lock:
            self._require_established()
            if self._local_close_sent:
                raise LinkClosedError("CLOSE has already been sent")
            view = memoryview(data)
            for start in range(0, len(view), self._payload_limit):
                remaining = None if deadline is None else deadline - self._clock()
                if remaining is not None and remaining <= 0:
                    raise LinkTimeoutError("DATA timed out")
                chunk = bytes(view[start : start + self._payload_limit])
                with self._condition:
                    offset = self._tx_next
                    end = offset + len(chunk)
                    if end > _STREAM_OFFSET_LIMIT:
                        raise LinkError("stream offset exhausted; open a new session")
                    if self._peer_closed:
                        raise LinkClosedError("peer has closed the stream")
                    frame = Frame(
                        FrameType.DATA,
                        session=self._session,
                        seq=offset,
                        ack=self._rx_next,
                        payload=chunk,
                    )
                self._request("DATA", frame, timeout=remaining, expected_ack=end)
            return len(data)

    def recv(self, max_bytes: int = 4096, timeout: Optional[float] = None):
        """Return received bytes, None on timeout, or b'' on orderly peer EOF."""

        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be non-negative or None")
        with self._condition:
            deadline = None if timeout is None else self._clock() + timeout
            while not self._rx_buffer:
                if self._fatal_error is not None:
                    raise self._fatal_error
                if self._peer_closed or self._closed:
                    return b""
                if deadline is None:
                    self._condition.wait()
                else:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        return None
                    self._condition.wait(remaining)
            result = bytes(self._rx_buffer[:max_bytes])
            del self._rx_buffer[:max_bytes]
            return result

    def send_log(self, text: str) -> None:
        """Send an unreliably delivered UTF-8 LOG frame."""

        self._require_established()
        if self._fast_mode:
            raise LinkError("unscheduled LOG is not supported in PC-controlled mode")
        payload = text.encode("utf-8")
        if len(payload) > _MAX_PAYLOAD_SIZE:
            raise ValueError("LOG payload is too large")
        self._write_frame(Frame(FrameType.LOG, session=self._session, payload=payload))

    def close_stream(self) -> None:
        """Send best-effort CLOSE; the protocol has no CLOSE_ACK."""

        with self._operation_lock:
            with self._condition:
                if not self._established or self._local_close_sent:
                    return
                self._local_close_sent = True
                if self._fast_mode:
                    self._fast_close_pending = True
                    return
                frame = Frame(FrameType.CLOSE, session=self._session)
            self._write_frame(frame)

    def cancel_stream(self) -> None:
        """Wake blocked senders and best-effort reset a cancelled application."""
        self._fail(LinkClosedError("stream cancelled locally"))
        try:
            if self._established and not self._closed:
                self._write_frame(Frame(FrameType.RST, session=self._session))
        except LinkError:
            pass
        finally:
            self.close(send_close=False)

    def close(self, send_close: bool = True) -> None:
        with self._lock:
            if self._closed:
                return
        if send_close and self._established and not self._local_close_sent:
            acquired = self._operation_lock.acquire(blocking=False)
            if acquired:
                try:
                    fast_flush = False
                    legacy_close_frame: Optional[Frame] = None
                    with self._condition:
                        if self._established and not self._local_close_sent:
                            self._local_close_sent = True
                            if self._fast_mode:
                                self._fast_close_pending = True
                                fast_flush = True
                            else:
                                legacy_close_frame = Frame(FrameType.CLOSE, session=self._session)
                    if legacy_close_frame is not None:
                        self._write_frame(legacy_close_frame)
                    if fast_flush:
                        flush_deadline = self._clock() + 0.35
                        while self._clock() < flush_deadline:
                            with self._condition:
                                if not self._fast_close_pending or self._closed:
                                    break
                            time.sleep(0.03)
                except LinkError as exc:
                    LOGGER.debug("could not send CLOSE: %s", exc)
                finally:
                    self._operation_lock.release()
            else:
                self._fail(LinkClosedError("link closed while operation in flight"))
        self._stop.set()
        with self._condition:
            self._closed = True
            if self._pending is not None and not self._pending.done:
                self._pending.error = LinkClosedError("link closed")
                self._pending.done = True
                self._pending = None
            self._condition.notify_all()
        try:
            self._transport.close()
        except Exception:
            pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def __enter__(self) -> "LoraLink":
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


def format_stats(stats: LinkStats) -> str:
    """Format a stable one-line statistics summary for stderr/CLI output."""

    return " ".join(
        "{}={}".format(name, value)
        for name, value in dataclasses.asdict(stats).items()
    )
