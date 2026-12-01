param(
    [ValidateRange(1, 65535)][int]$Port = 8766,
    [string]$Python,
    [string]$Config
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $projectRoot '.venv\Scripts\python.exe' }
if (-not $Config) { $Config = Join-Path $projectRoot 'harness.yaml' }
if (-not (Test-Path -LiteralPath $Python)) { throw 'Python environment missing. Run scripts/setup.ps1 or pass -Python.' }
$Python = (Resolve-Path -LiteralPath $Python).Path
$Config = (Resolve-Path -LiteralPath $Config).Path
& $Python (Join-Path $PSScriptRoot 'doctor.py') --config $Config --port $Port
if ($LASTEXITCODE -ne 0) { throw 'Preflight failed. Check README.md; no service was started.' }
Push-Location $projectRoot
try {
    & $Python -m agent_harness.cli --config $Config serve --port $Port
    if ($LASTEXITCODE -ne 0) { throw 'Harness stopped with an error. Inspect the terminal log.' }
} finally { Pop-Location }
