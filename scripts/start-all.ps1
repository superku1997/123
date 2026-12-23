#requires -Version 5.1
<#
  Jeepay 本地环境一键启动
  用法：
    powershell -ExecutionPolicy Bypass -File .\scripts\start-all.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\start-all.ps1 -SkipInfra      # 只启动 Java/前端
    powershell -ExecutionPolicy Bypass -File .\scripts\start-all.ps1 -SkipFrontend   # 不启动前端
  说明：
    - 已监听端口的组件会自动跳过，可重复执行。
    - 日志输出到 scripts\logs\ 目录。
#>
param(
    [switch]$SkipInfra,
    [switch]$SkipFrontend
)

$ErrorActionPreference = 'Continue'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $ScriptDir
$JeepayDir = Join-Path $Root 'jeepay'
$UiDir = Join-Path $Root 'jeepay-ui\jeepay-ui-manager'
$Tools = 'D:\softwareTestNote'
$LogDir = Join-Path $ScriptDir 'logs'
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

$env:JAVA_HOME = Join-Path $Tools 'jdk'
$env:ROCKETMQ_HOME = Join-Path $Tools 'rocketmq\rocketmq-all-5.5.1-bin-release'
$env:Path = (Join-Path $env:JAVA_HOME 'bin') + ';' + (Join-Path $Tools 'apache-maven-3.10.2\bin') + ';' + (Join-Path $Tools 'nodejs') + ';' + $env:Path

$Mvn = Join-Path $Tools 'apache-maven-3.10.2\bin\mvn.cmd'
$Npm = Join-Path $Tools 'nodejs\npm.cmd'
$RedisDir = Join-Path $Tools 'redis'
$AmqBat = Join-Path $Tools 'apache\apache-activemq-5.19.12\bin\activemq.bat'
$RmqBin = Join-Path $env:ROCKETMQ_HOME 'bin'

function Test-Port([int]$Port) {
    $hit = netstat -ano | Select-String 'LISTENING' | Select-String (":{0}\s" -f $Port)
    return ($null -ne $hit)
}

function Start-Bg([string]$Name, [string]$FilePath, [string]$Arguments, [string]$WorkDir) {
    $out = Join-Path $LogDir ($Name + '.out.log')
    $err = Join-Path $LogDir ($Name + '.err.log')
    Start-Process -FilePath $FilePath -ArgumentList $Arguments -WorkingDirectory $WorkDir `
        -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err | Out-Null
    Write-Host ("  [启动] {0}  -> {1}" -f $Name, $out) -ForegroundColor Cyan
}

function Start-Bg-Cmd([string]$Name, [string]$CommandLine, [string]$WorkDir) {
    Start-Bg $Name 'cmd.exe' ('/c "{0}"' -f $CommandLine) $WorkDir
}

function Wait-Port([int]$Port, [string]$Name, [int]$TimeoutSec) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.Elapsed.TotalSeconds -lt $TimeoutSec) {
        if (Test-Port $Port) {
            Write-Host ("  [就绪] {0} :{1} ({2:N0}s)" -f $Name, $Port, $sw.Elapsed.TotalSeconds) -ForegroundColor Green
            return $true
        }
        Start-Sleep -Seconds 2
    }
    Write-Host ("  [超时] {0} :{1} 未就绪，请查看 logs\{2}.err.log" -f $Name, $Port, $Name) -ForegroundColor Yellow
    return $false
}

function Check-Guide($Port, $Name) {
    if (Test-Port $Port) {
        Write-Host ("  [已运行] {0} :{1}" -f $Name, $Port) -ForegroundColor DarkGray
        return $true
    }
    return $false
}

Write-Host ''
Write-Host '========== Jeepay 本地环境启动 ==========' -ForegroundColor White
Write-Host ("项目目录: {0}" -f $Root)
Write-Host ''

if (-not $SkipInfra) {
    Write-Host '--- 基础设施 ---' -ForegroundColor White

    if (-not (Check-Guide 6379 'Redis')) {
        Start-Bg 'redis' (Join-Path $RedisDir 'redis-server.exe') 'redis.windows.conf' $RedisDir
        Wait-Port 6379 'Redis' 30 | Out-Null
    }

    if (-not (Check-Guide 61616 'ActiveMQ')) {
        Start-Bg-Cmd 'activemq' ('"{0}" start' -f $AmqBat) (Join-Path $Tools 'apache\apache-activemq-5.19.12\bin')
        Wait-Port 61616 'ActiveMQ' 120 | Out-Null
    }

    if (-not (Check-Guide 9876 'RocketMQ NameServer')) {
        Start-Bg-Cmd 'rmq-namesrv' ('"{0}"' -f (Join-Path $RmqBin 'mqnamesrv.cmd')) $RmqBin
        Wait-Port 9876 'NameServer' 60 | Out-Null
    }

    if (-not (Check-Guide 10911 'RocketMQ Broker')) {
        $cmd = '"{0}" -n 127.0.0.1:9876 -c "{1}"' -f (Join-Path $RmqBin 'mqbroker.cmd'), (Join-Path $env:ROCKETMQ_HOME 'conf\broker.conf')
        Start-Bg-Cmd 'rmq-broker' $cmd $RmqBin
        Wait-Port 10911 'Broker' 120 | Out-Null
    }
}

Write-Host '--- 后端服务 ---' -ForegroundColor White

if (-not (Check-Guide 9216 '运营平台 manager')) {
    Start-Bg-Cmd 'manager' ('"{0}" -pl jeepay-manager spring-boot:run -DskipTests' -f $Mvn) $JeepayDir
    Wait-Port 9216 'manager' 300 | Out-Null
}

if (-not (Check-Guide 9218 '商户系统 merchant')) {
    Start-Bg-Cmd 'merchant' ('"{0}" -pl jeepay-merchant spring-boot:run -DskipTests' -f $Mvn) $JeepayDir
    Wait-Port 9218 'merchant' 300 | Out-Null
}

if (-not (Check-Guide 9217 '支付网关 payment')) {
    Start-Bg-Cmd 'payment' ('"{0}" -pl jeepay-payment spring-boot:run -DskipTests' -f $Mvn) $JeepayDir
    Wait-Port 9217 'payment' 300 | Out-Null
}

if (-not $SkipFrontend) {
    Write-Host '--- 前端 ---' -ForegroundColor White
    if (-not (Check-Guide 8000 '运营平台 UI')) {
        Start-Bg-Cmd 'ui-manager' ('"{0}" run dev' -f $Npm) $UiDir
        Wait-Port 8000 '运营平台 UI' 180 | Out-Null
    }
}

Write-Host ''
Write-Host '--- 启动结果 ---' -ForegroundColor White
$rows = @(
    @{ Port = 3306;  Name = 'MySQL' },
    @{ Port = 6379;  Name = 'Redis' },
    @{ Port = 61616; Name = 'ActiveMQ' },
    @{ Port = 9876;  Name = 'RocketMQ NameServer' },
    @{ Port = 10911; Name = 'RocketMQ Broker' },
    @{ Port = 9216;  Name = '运营平台 manager' },
    @{ Port = 9218;  Name = '商户系统 merchant' },
    @{ Port = 9217;  Name = '支付网关 payment' },
    @{ Port = 8000;  Name = '运营平台 UI' }
)
foreach ($r in $rows) {
    if (Test-Port $r.Port) {
        Write-Host ("  [OK]   {0,-22} :{1}" -f $r.Name, $r.Port) -ForegroundColor Green
    } else {
        Write-Host ("  [MISS] {0,-22} :{1}" -f $r.Name, $r.Port) -ForegroundColor Red
    }
}

Write-Host ''
Write-Host '运营平台: http://localhost:8000/index.html   (jeepay / jeepay123)' -ForegroundColor White
Write-Host '支付网关: http://localhost:9217            商户系统: http://localhost:9218' -ForegroundColor White
Write-Host '一键支付: 双击项目根目录的 一键支付.html' -ForegroundColor White
Write-Host ''
