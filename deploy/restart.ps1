param([switch]$Production, [ValidateRange(1, 65535)][int]$FrontendPort = 5173)
# 先停后起：停止只有 stop.ps1 一份实现，启动只有 start.ps1 一份实现。
$ServiceArguments = $args
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'stop.ps1') @ServiceArguments -FrontendPort $FrontendPort
if ($LASTEXITCODE -ne 0) { throw "停止工作台失败（退出码 $LASTEXITCODE），没有启动新服务。" }
$startArgs = @{ FrontendPort = $FrontendPort }
if ($Production) { $startArgs.Production = $true }
& (Join-Path $PSScriptRoot 'start.ps1') @startArgs @ServiceArguments
exit $LASTEXITCODE
