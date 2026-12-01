param([string]$Python, [switch]$WithDatabase)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $projectRoot '.venv\Scripts\python.exe' }
if ($WithDatabase -and -not $env:HARNESS_TEST_POSTGRES_DSN) {
    throw 'Set HARNESS_TEST_POSTGRES_DSN to a separate test database. Never use the running service database.'
}
Push-Location $projectRoot
try {
    & $Python -m pytest -q -ra
    if ($LASTEXITCODE -ne 0) { throw 'Backend tests failed.' }
    Push-Location (Join-Path $projectRoot 'frontend')
    try {
        & npm.cmd test
        if ($LASTEXITCODE -ne 0) { throw 'Frontend tests failed.' }
    } finally { Pop-Location }
} finally { Pop-Location }
