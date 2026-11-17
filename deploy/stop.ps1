param([ValidateRange(1, 65535)][int]$FrontendPort = 5173)
# Keep Python options out of PowerShell's common-parameter binding (e.g. --db).
$ServiceArguments = $args
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath (Join-Path $project 'backend')
try {
    # Resolve the same default/CLI port as the backend, including --port=NNNN.
    $port = python -c "import argparse; from agent_platform.settings.platform import read_settings; p = argparse.ArgumentParser(add_help=False); p.add_argument('--port', type=int, default=read_settings()['service']['port']); print(p.parse_known_args()[0].port)" @ServiceArguments
    if ($LASTEXITCODE -ne 0) { throw "解析后端端口失败（退出码 $LASTEXITCODE），见上面的输出。" }
    $apiUrl = "http://127.0.0.1:$port"
    $listener = Get-NetTCPConnection -State Listen -ErrorAction Stop |
        Where-Object { $_.LocalPort -eq [int]$port } | Select-Object -First 1
    if ($null -eq $listener) {
        Write-Host "工作台没有在运行（$apiUrl 没有监听），不需要停止。"
        exit 0
    }
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)" -ErrorAction Stop
    if ($null -eq $owner -or $owner.CommandLine -notmatch '\s-m\s+agent_platform\s+serve(?:\s|$)') {
        throw "端口 $port 被 PID $($listener.OwningProcess) 占用，但它不是 agent_platform serve 进程，未停止任何东西。"
    }
    $service = Get-Process -Id $listener.OwningProcess -ErrorAction Stop
    $session = Invoke-RestMethod -Uri "$apiUrl/api/session" -TimeoutSec 10
    if (-not $session.can_shutdown -or -not $session.token) {
        throw "服务 $apiUrl 没有给出可停止的会话（can_shutdown / token 缺失），未停止。"
    }
    Write-Host "正在停止工作台 $apiUrl；有运行中的执行会等它收尾..."
    $body = @{ action = 'shutdown'; token = $session.token } | ConvertTo-Json -Compress
    $result = Invoke-RestMethod -Uri "$apiUrl/api/action" -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 10
    if (-not $result.ok) { throw "服务没有确认停止：$($result | ConvertTo-Json -Depth 10 -Compress)" }
    # The backend owns the configurable drain deadline and timeout action.
    # Wait for actual exit; a separate launcher deadline must not override it.
    Wait-Process -InputObject $service -ErrorAction Stop
    # The launcher stops its Vite in finally after Python exits.
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        $frontendListening = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
            Where-Object { $_.Port -eq $FrontendPort }
        if (-not $frontendListening) { break }
        Start-Sleep -Milliseconds 200
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($frontendListening) {
        throw "后端已停止，但前端仍占用端口 $FrontendPort；结束该 node 进程后再启动。"
    }
    Write-Host '工作台已停止。'
}
finally { Pop-Location }
