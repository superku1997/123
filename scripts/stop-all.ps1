#requires -Version 5.1
<#
  Jeepay 本地环境停止
  用法：
    powershell -ExecutionPolicy Bypass -File .\scripts\stop-all.ps1          # 只停 Java 服务和前端
    powershell -ExecutionPolicy Bypass -File .\scripts\stop-all.ps1 -All     # 连同 Redis / MQ 一起停
#>
param(
    [switch]$All
)

$ErrorActionPreference = 'Continue'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Tools = 'D:\softwareTestNote'
$env:JAVA_HOME = Join-Path $Tools 'jdk'
$env:ROCKETMQ_HOME = Join-Path $Tools 'rocketmq\rocketmq-all-5.5.1-bin-release'
$RmqBin = Join-Path $env:ROCKETMQ_HOME 'bin'
$AmqHome = Join-Path $Tools 'apache\apache-activemq-5.19.12'

function Stop-ByPort([int]$Port, [string]$Name) {
    $lines = netstat -ano | Select-String 'LISTENING' | Select-String (":{0}\s" -f $Port)
    if ($null -eq $lines) {
        Write-Host ("  [跳过] {0} :{1} 未运行" -f $Name, $Port) -ForegroundColor DarkGray
        return
    }
    $pids = @()
    foreach ($l in $lines) {
        $parts = ($l.Line.Trim() -split '\s+')
        $procId = $parts[-1]
        if ($procId -match '^\d+$' -and $pids -notcontains [int]$procId) { $pids += [int]$procId }
    }
    foreach ($procId in $pids) {
        try {
            Stop-Process -Id $procId -Force -ErrorAction Stop
            Write-Host ("  [停止] {0} :{1} (PID {2})" -f $Name, $Port, $procId) -ForegroundColor Yellow
        } catch {
            Write-Host ("  [失败] {0} :{1} (PID {2}) - {3}" -f $Name, $Port, $procId, $_.Exception.Message) -ForegroundColor Red
        }
    }
}

Write-Host ''
Write-Host '========== Jeepay 本地环境停止 ==========' -ForegroundColor White

Stop-ByPort 8000 '运营平台 UI'
Stop-ByPort 9217 '支付网关 payment'
Stop-ByPort 9218 '商户系统 merchant'
Stop-ByPort 9216 '运营平台 manager'

if ($All) {
    Write-Host '--- 基础设施 ---' -ForegroundColor White

    if (Test-Path (Join-Path $RmqBin 'mqshutdown.cmd')) {
        & (Join-Path $RmqBin 'mqshutdown.cmd') broker 2>$null | Out-Null
        & (Join-Path $RmqBin 'mqshutdown.cmd') namesrv 2>$null | Out-Null
        Write-Host '  [停止] RocketMQ Broker / NameServer' -ForegroundColor Yellow
    }

    if (Test-Path (Join-Path $AmqHome 'bin\activemq.bat')) {
        Start-Process -FilePath (Join-Path $AmqHome 'bin\activemq.bat') -ArgumentList 'stop' `
            -WorkingDirectory (Join-Path $AmqHome 'bin') -WindowStyle Hidden | Out-Null
        Write-Host '  [停止] ActiveMQ' -ForegroundColor Yellow
    }

    $redisCli = Join-Path $Tools 'redis\redis-cli.exe'
    if (Test-Path $redisCli) {
        & $redisCli -h 127.0.0.1 -p 6379 shutdown 2>$null | Out-Null
        Write-Host '  [停止] Redis' -ForegroundColor Yellow
    }
}

Write-Host ''
Write-Host '完成。' -ForegroundColor White
Write-Host ''
