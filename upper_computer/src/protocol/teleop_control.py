# @file: src/protocol/teleop_control.py
# @brief: Shared G1 dual-track 5Hz teleop keymap, velocity-to-command mapper, and stateful keyboard controller reused by homepage & SLAM mapping.
# @exports: TELEOP_TICK_INTERVAL_MS, TELEOP_ONE_SHOT_KEYS, TELEOP_TRANSLATION_KEYS, TELEOP_ROTATION_KEYS, get_teleop_config_dict, map_velocity_to_g1_command, parse_teleop_command, normalize_qt_key, TeleopSessionSequencer, TeleopKeyController

from __future__ import annotations

import threading
from typing import Any, Dict, List, Tuple
import uuid

TELEOP_TICK_INTERVAL_MS = 200

TELEOP_ONE_SHOT_KEYS: Dict[str, str] = {
    "1": "STAND",
    "2": "GAIT",
    "Space": "STOP",
}

TELEOP_TRANSLATION_KEYS: Dict[str, str] = {
    "w": "FORWARD,2",
    "W": "FORWARD,2",
    "s": "BACKWARD,2",
    "S": "BACKWARD,2",
    "a": "MOVE_LEFT,2",
    "A": "MOVE_LEFT,2",
    "d": "MOVE_RIGHT,2",
    "D": "MOVE_RIGHT,2",
}

TELEOP_ROTATION_KEYS: Dict[str, str] = {
    "q": "TURN_LEFT,1",
    "Q": "TURN_LEFT,1",
    "e": "TURN_RIGHT,1",
    "E": "TURN_RIGHT,1",
}


def get_teleop_config_dict() -> Dict[str, Any]:
    """Return canonical G1 teleop keymap and loop interval shared across Web UI and Qt Desktop."""
    return {
        "tick_interval_ms": TELEOP_TICK_INTERVAL_MS,
        "one_shot_keys": dict(TELEOP_ONE_SHOT_KEYS),
        "translation_keys": dict(TELEOP_TRANSLATION_KEYS),
        "rotation_keys": dict(TELEOP_ROTATION_KEYS),
    }


def map_velocity_to_g1_command(vx: float, vy: float, vyaw: float) -> str:
    """Map directional pad velocity vector into homepage-compatible G1 discrete command string."""
    ax, ay, az = abs(float(vx)), abs(float(vy)), abs(float(vyaw))
    if ax >= ay and ax > 0.05:
        return "FORWARD,2" if vx > 0 else "BACKWARD,2"
    if ay > 0.05:
        return "MOVE_LEFT,2" if vy > 0 else "MOVE_RIGHT,2"
    if az > 0.05:
        return "TURN_LEFT,1" if vyaw > 0 else "TURN_RIGHT,1"
    return "STOP"


def parse_teleop_command(command_str: str) -> Tuple[str, List[str]]:
    """Split a homepage-style command string such as 'FORWARD,2' into (command, params)."""
    parts = [p.strip().upper() for p in (command_str or "").split(",") if p.strip()]
    if not parts:
        return "STOP", []
    return parts[0], parts[1:]


_VK_TO_TOKEN: Dict[int, str] = {
    0x20: "Space", 0x31: "1", 0x32: "2", 0x41: "a", 0x44: "d", 0x45: "e", 0x51: "q", 0x53: "s", 0x57: "w",
}
_SCANCODE_TO_TOKEN: Dict[int, str] = {
    0x39: "Space", 0x02: "1", 0x03: "2", 0x10: "q", 0x11: "w", 0x12: "e", 0x1E: "a", 0x1F: "s", 0x20: "d",
}


def normalize_qt_key(key_code: int, text: str = "", native_vk: int = 0, native_scan_code: int = 0) -> str:
    """Convert Qt key code/text/native physical codes into canonical key token matching Web Console homepage bindings."""
    if key_code == 0x20 or text == " ":
        return "Space"
    if 65 <= key_code <= 90:
        return chr(key_code).lower()
    if 48 <= key_code <= 57:
        return chr(key_code)
    t = (text or "").strip()
    if t in TELEOP_ONE_SHOT_KEYS or t in TELEOP_TRANSLATION_KEYS or t in TELEOP_ROTATION_KEYS:
        return t.lower() if len(t) == 1 and t.isalpha() else t
    if native_vk in _VK_TO_TOKEN:
        return _VK_TO_TOKEN[native_vk]
    if native_scan_code in _SCANCODE_TO_TOKEN:
        return _SCANCODE_TO_TOKEN[native_scan_code]
    return ""


class TeleopSessionSequencer:
    """Thread-safe monotonic teleop request sequence generator paired with a per-session UUID."""

    def __init__(self, session_id: str = "") -> None:
        self.session_id = (session_id or uuid.uuid4().hex[:12]).strip()
        self._lock = threading.Lock()
        self._seq = 0

    def next_meta(self) -> Dict[str, Any]:
        with self._lock:
            self._seq += 1
            return {"teleop_session": self.session_id, "teleop_seq": self._seq}


class TeleopKeyController:
    """Framework-agnostic dual-track 5Hz teleop key state machine identical to Web Console RobotControl."""

    def __init__(self) -> None:
        self.active_translation: List[str] = []
        self.active_rotation: List[str] = []

    def is_idle(self) -> bool:
        return not self.active_translation and not self.active_rotation

    def active_tokens(self) -> List[str]:
        return list(self.active_translation) + list(self.active_rotation)

    def current_tick_commands(self) -> List[str]:
        cmds: List[str] = []
        if self.active_translation:
            cmd = TELEOP_TRANSLATION_KEYS.get(self.active_translation[-1])
            if cmd:
                cmds.append(cmd)
        if self.active_rotation:
            cmd = TELEOP_ROTATION_KEYS.get(self.active_rotation[-1])
            if cmd:
                cmds.append(cmd)
        return cmds

    def key_press(self, key_token: str, is_repeat: bool = False) -> Dict[str, Any]:
        tok = self._canon(key_token)
        if not tok:
            return {"handled": False, "kind": None, "commands": [], "emergency_stop": False, "start_timer": False}
        if tok in TELEOP_TRANSLATION_KEYS:
            if not is_repeat and tok not in self.active_translation:
                self.active_translation.append(tok)
            return {
                "handled": True, "kind": "translation",
                "commands": [] if is_repeat else self.current_tick_commands(),
                "emergency_stop": False, "start_timer": not is_repeat,
            }
        if tok in TELEOP_ROTATION_KEYS:
            if not is_repeat and tok not in self.active_rotation:
                self.active_rotation.append(tok)
            return {
                "handled": True, "kind": "rotation",
                "commands": [] if is_repeat else self.current_tick_commands(),
                "emergency_stop": False, "start_timer": not is_repeat,
            }
        if tok in TELEOP_ONE_SHOT_KEYS:
            if is_repeat:
                return {"handled": True, "kind": "one_shot", "commands": [], "emergency_stop": False, "start_timer": False}
            cmd = TELEOP_ONE_SHOT_KEYS[tok]
            if cmd == "STOP":
                self.clear()
                return {"handled": True, "kind": "one_shot", "commands": ["STOP", "STAND"], "emergency_stop": True, "start_timer": False}
            return {"handled": True, "kind": "one_shot", "commands": [cmd], "emergency_stop": False, "start_timer": False}
        return {"handled": False, "kind": None, "commands": [], "emergency_stop": False, "start_timer": False}

    def key_release(self, key_token: str, is_repeat: bool = False) -> Dict[str, Any]:
        if is_repeat:
            return {"handled": False, "stop_timer": False, "send_soft_stop": False}
        tok = self._canon(key_token)
        if not tok:
            return {"handled": False, "stop_timer": False, "send_soft_stop": False}
        removed = False
        if tok in TELEOP_TRANSLATION_KEYS and tok in self.active_translation:
            self.active_translation.remove(tok)
            removed = True
        if tok in TELEOP_ROTATION_KEYS and tok in self.active_rotation:
            self.active_rotation.remove(tok)
            removed = True
        if removed:
            idle = self.is_idle()
            return {"handled": True, "stop_timer": idle, "send_soft_stop": idle}
        if tok in TELEOP_ONE_SHOT_KEYS:
            return {"handled": True, "stop_timer": False, "send_soft_stop": False}
        return {"handled": False, "stop_timer": False, "send_soft_stop": False}

    def clear(self) -> bool:
        had_active = not self.is_idle()
        self.active_translation.clear()
        self.active_rotation.clear()
        return had_active

    @staticmethod
    def _canon(key_token: str) -> str:
        t = (key_token or "").strip()
        if t in (" ", "Space", "Spacebar", "space"):
            return "Space"
        if len(t) == 1 and t.isalpha():
            t = t.lower()
        if t in TELEOP_TRANSLATION_KEYS or t in TELEOP_ROTATION_KEYS or t in TELEOP_ONE_SHOT_KEYS:
            return t
        return ""
