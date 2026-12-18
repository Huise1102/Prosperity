# 创建 Prosperity Harness 的桌面 / 开始菜单快捷方式（带自定义图标）
# 用法: .\scripts\create-shortcut.ps1
#       .\scripts\create-shortcut.ps1 -Remove      # 删除快捷方式
param([switch]$Remove)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$desktopDir = Join-Path $root "desktop"
$electron = Join-Path $desktopDir "node_modules\electron\dist\electron.exe"
$icon = Join-Path $desktopDir "build\icon-c2.ico"

$targets = @(
  (Join-Path ([Environment]::GetFolderPath("Desktop")) "Prosperity Harness.lnk"),
  (Join-Path ([Environment]::GetFolderPath("Programs")) "Prosperity Harness.lnk")
)

if ($Remove) {
  foreach ($t in $targets) {
    if (Test-Path $t) { Remove-Item $t -Force; Write-Host "已删除: $t" }
  }
  exit 0
}

if (-not (Test-Path $electron)) {
  Write-Host "找不到 Electron: $electron" -ForegroundColor Yellow
  Write-Host "请先执行:  cd desktop;  pnpm install"
  exit 1
}
if (-not (Test-Path $icon)) {
  Write-Host "找不到图标: $icon" -ForegroundColor Yellow
  exit 1
}

$shell = New-Object -ComObject WScript.Shell
foreach ($path in $targets) {
  $lnk = $shell.CreateShortcut($path)
  $lnk.TargetPath = $electron
  $lnk.Arguments = '"' + $desktopDir + '"'
  $lnk.WorkingDirectory = $desktopDir
  $lnk.IconLocation = "$icon,0"
  $lnk.Description = "Prosperity Harness - 本地 / AutoDL / API 三栈 Agent Harness"
  $lnk.WindowStyle = 1
  $lnk.Save()
  Write-Host "已创建: $path" -ForegroundColor Green
}

# 回读校验（确认目标、图标、工作目录都写进去了）
$check = $shell.CreateShortcut($targets[0])
Write-Host ""
Write-Host "桌面快捷方式校验:" -ForegroundColor Cyan
Write-Host "  目标    : $($check.TargetPath)"
Write-Host "  参数    : $($check.Arguments)"
Write-Host "  图标    : $($check.IconLocation)"
Write-Host "  工作目录: $($check.WorkingDirectory)"
