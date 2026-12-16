$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot
try {
    python ai_execution_plan/run_quality_gate.py --full
    if ($LASTEXITCODE -ne 0) { throw "Quality gate failed (exit=$LASTEXITCODE)." }
} finally {
    Pop-Location
}
