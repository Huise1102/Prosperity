# 让手机/局域网访问 harness：绑 0.0.0.0 并打印内网地址
# 用法： .\scripts\serve-lan.ps1            （默认 8000）
#        .\scripts\serve-lan.ps1 -Port 8100
param([int]$Port = 8000)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
  Write-Host "找不到 $py，先创建虚拟环境：" -ForegroundColor Yellow
  Write-Host "  python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt"
  exit 1
}

$ips = Get-NetIPAddress -AddressFamily IPv4 |
  Where-Object {
    $_.IPAddress -notlike "127.*" -and
    $_.IPAddress -notlike "169.254.*" -and
    $_.InterfaceAlias -notmatch "VMware|Radmin|Loopback|Bluetooth|Teredo|虚拟"
  } |
  # 真实网卡优先（WLAN / 以太网），避免把虚拟网卡地址当推荐值
  Sort-Object @{ Expression = { if ($_.InterfaceAlias -match "WLAN|Wi-?Fi|以太网|Ethernet") { 0 } else { 1 } } } |
  Select-Object -ExpandProperty IPAddress

Write-Host "harness 监听 0.0.0.0:$Port（局域网可访问）" -ForegroundColor Cyan
Write-Host "  本机：   http://127.0.0.1:$Port"
foreach ($ip in $ips) { Write-Host "  局域网： http://${ip}:$Port" -ForegroundColor Green }
Write-Host "  手机 App 里「服务器地址」填上面那条局域网地址" -ForegroundColor DarkGray
Write-Host "  注意：Windows 防火墙可能拦截，首次会弹窗，选「允许专用网络」" -ForegroundColor DarkGray

$env:PYTHONIOENCODING = "utf-8"
$env:HARNESS_BIND = "0.0.0.0"
Push-Location (Join-Path $root "backend")
try {
  & $py -m uvicorn app.main:app --host 0.0.0.0 --port $Port
} finally {
  Pop-Location
}
