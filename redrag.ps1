param(
    [Parameter(Position=0)][ValidateSet('local','aws','use','release')][string]$Environment = 'local',
    [Parameter(Position=1)][string]$Action = 'status',
    [string]$Url,
    [int]$Port,
    [string]$ProfileName,
    [string]$Archive,
    [string]$KeyFile,
    [switch]$NoOpen
)
$ErrorActionPreference = 'Stop'
$redragPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $redragPython)) {
    throw '먼저 저장소에서 uv sync --locked를 실행해 주세요.'
}
$redragArguments = @('-m', 'deploy.environments', $Environment, $Action)
if ($Environment -eq 'release') {
    $redragArguments = @('-X', 'utf8', '-m', 'deploy.release', $Action)
    if ($ProfileName -or $Action -in @('backup','restore','monitor','reset')) {
        $redragArguments = @('-X', 'utf8', '-m', 'deploy.local_ops', $Action)
        if ($ProfileName) { $redragArguments += @('--profile', $ProfileName) }
        if ($Archive) { $redragArguments += @('--archive', (Resolve-Path -LiteralPath $Archive).Path) }
        if ($KeyFile) { $redragArguments += @('--key-file', (Resolve-Path -LiteralPath $KeyFile).Path) }
    }
    if ($Port) { $redragArguments += @('--port', $Port) }
}
if ($Url) { $redragArguments += @('--url', $Url) }
if ($NoOpen) { $redragArguments += '--no-open' }
Push-Location -LiteralPath $PSScriptRoot
try {
    & $redragPython @redragArguments
    $redragExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $redragExitCode
