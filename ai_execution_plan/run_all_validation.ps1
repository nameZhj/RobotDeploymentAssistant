$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot
try {
    Write-Host "=== [1/2] Auditing Hygiene & Syncing Hydrogen High INDEX.md ===" -ForegroundColor Cyan
    python ai_execution_plan/verify_deep_closure.py
    if ($LASTEXITCODE -ne 0) { throw "Hygiene check failed." }

    Write-Host "=== [2/2] Checking Python Syntax (No Unit Tests Allowed) ===" -ForegroundColor Cyan
    python -m compileall -q upper_computer/src lower_computer/src
    if ($LASTEXITCODE -ne 0) { throw "Python syntax compilation failed." }

    Write-Host "[ALL PASS] Hygiene & Syntax Closure Verified!" -ForegroundColor Green
} finally {
    Pop-Location
}
