# Run the local experiment using an already available Postgres image.
# Requires the repository and MOA virtual environments. Stop the interactive MOA first.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$previousPath = $env:PYTHONPATH
$previousDb = $env:REDRAG_TEST_DATABASE_URL
$previousPassword = $env:POSTGRES_PASSWORD
$container = $null
Push-Location $PSScriptRoot
try {
    $env:PYTHONPATH = "$root\src;$root\tests;$root\.venv\Lib\site-packages"
    $env:POSTGRES_PASSWORD = [guid]::NewGuid().ToString('N')
    $name = 'redrag-moa-' + [guid]::NewGuid().ToString('N')
    $id = docker run --pull never --rm --detach --name $name -e POSTGRES_PASSWORD -p 127.0.0.1::5432 postgres:17-alpine
    if ($LASTEXITCODE -or $id -notmatch '^[a-f0-9]{64}$') { throw 'Temporary database startup failed' }
    $container = $id
    $port = (docker port $id 5432/tcp).Split(':')[-1]
    if ($LASTEXITCODE -or $port -notmatch '^[0-9]+$') { throw 'Temporary port unavailable' }
    $env:REDRAG_TEST_DATABASE_URL = "postgresql://postgres:$($env:POSTGRES_PASSWORD)@127.0.0.1:$port/postgres"
    for ($i=0; $i -lt 45; $i++) {
        docker exec $id pg_isready -U postgres -h 127.0.0.1 -q
        if (!$LASTEXITCODE) { break }
        Start-Sleep -Seconds 1
    }
    if ($LASTEXITCODE) { throw 'Temporary database not ready' }
    & $python -B -u -X utf8 planner_benchmark.py
    if ($LASTEXITCODE) { throw 'MOA experiment incomplete' }
} finally {
    $env:PYTHONPATH = $previousPath
    $env:REDRAG_TEST_DATABASE_URL = $previousDb
    $env:POSTGRES_PASSWORD = $previousPassword
    Pop-Location
    if ($container) { docker stop $container | Out-Null }
}
