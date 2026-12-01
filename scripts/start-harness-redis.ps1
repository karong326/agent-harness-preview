$ErrorActionPreference = 'Stop'
$name = 'harness-redis'
$running = & docker inspect --format '{{.State.Running}}' $name 2>$null
if ($LASTEXITCODE -ne 0) {
    & docker run -d --name $name --restart unless-stopped `
        -p '127.0.0.1:6380:6379' `
        -v 'harness-redis-data:/data' `
        redis:7-alpine redis-server --appendonly yes --save 60 1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create Harness Redis container' }
} elseif ($running -ne 'true') {
    & docker start $name | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Failed to start Harness Redis container' }
}

$binding = & docker inspect --format '{{json .HostConfig.PortBindings}}' $name
if ($LASTEXITCODE -ne 0 -or $binding -notmatch '"HostIp":"127\.0\.0\.1","HostPort":"6380"') {
    throw 'harness-redis exists but is not bound to 127.0.0.1:6380; inspect it before using this project'
}
$reply = & docker exec $name redis-cli ping
if ($LASTEXITCODE -ne 0 -or $reply -ne 'PONG') { throw 'Harness Redis health check failed' }
Write-Output 'Harness Redis ready at redis://127.0.0.1:6380/0'
