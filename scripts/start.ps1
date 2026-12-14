param(
    [int]$Port = 8765,
    [string]$Serial = '',
    [string]$Profile = ''
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Test-Path 'school_profile.json')) {
    Write-Host '[提示] 未找到 school_profile.json，请先复制 school_profile.example.json 或运行 tools\probe_campus_venues.py 生成本校配置。' -ForegroundColor Yellow
}

$argsList = @('shuzhi_server.py', '--host', '127.0.0.1', '--port', "$Port")
if ($Serial) { $argsList += @('--serial', $Serial) }
if ($Profile) { $argsList += @('--profile', $Profile) }

Write-Host "启动数智体育单机控制台：http://127.0.0.1:$Port/" -ForegroundColor Cyan
python @argsList
