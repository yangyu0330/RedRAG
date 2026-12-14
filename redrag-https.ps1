param(
    [ValidateRange(1024,65535)][int]$Port = 18793,
    [switch]$Check,
    [switch]$NoOpen
)
$ErrorActionPreference = 'Stop'
$redragPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $redragPython)) {
    throw 'Run uv sync --locked in the repository first.'
}
$redragArguments = @('-X','utf8','-m','deploy.loopback','--port',$Port)
if ($NoOpen) { $redragArguments += '--no-open' }
if ($Check) { $redragArguments += '--check' }
Push-Location -LiteralPath $PSScriptRoot
try {
    & $redragPython @redragArguments
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $exitCode
