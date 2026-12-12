# 让手机/局域网访问 harness：绑 0.0.0.0 并打印内网地址
# 用法: .\scripts\serve-lan.ps1 [ -Port 8000 ]
param([int]$Port = 8000)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $pythonExe)) {
  Write-Host "找不到虚拟环境: $pythonExe" -ForegroundColor Yellow
  Write-Host "请先执行:"
  Write-Host "  python -m venv .venv"
  Write-Host "  .\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt"
  exit 1
}

# 收集真实网卡的 IPv4（排除回环、链路本地与虚拟网卡）
$candidates = Get-NetIPAddress -AddressFamily IPv4
$real = @()
foreach ($addr in $candidates) {
  if ($addr.IPAddress -like "127.*") { continue }
  if ($addr.IPAddress -like "169.254.*") { continue }
  if ($addr.InterfaceAlias -match "VMware|Radmin|Loopback|Bluetooth|Teredo|虚拟") { continue }
  $rank = 1
  if ($addr.InterfaceAlias -match "WLAN|Wi-?Fi|Ethernet|以太网") { $rank = 0 }
  $real += [pscustomobject]@{ IP = $addr.IPAddress; Rank = $rank; Adapter = $addr.InterfaceAlias }
}
$real = $real | Sort-Object Rank

Write-Host "harness 监听 0.0.0.0:$Port (局域网可访问)" -ForegroundColor Cyan
Write-Host "  本机: http://127.0.0.1:$Port"
foreach ($item in $real) {
  Write-Host ("  局域网: http://{0}:{1}   [{2}]" -f $item.IP, $Port, $item.If) -ForegroundColor Green
}
Write-Host "手机 App 的「连接」里填上面那条局域网地址" -ForegroundColor DarkGray
Write-Host "若手机连不上：Windows 防火墙首次会弹窗，请选「允许专用网络」" -ForegroundColor DarkGray

$env:PYTHONIOENCODING = "utf-8"
Push-Location (Join-Path $root "backend")
try {
  & $pythonExe -m uvicorn app.main:app --host 0.0.0.0 --port $Port
} finally {
  Pop-Location
}
