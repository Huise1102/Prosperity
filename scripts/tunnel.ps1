# AutoDL vLLM 隧道：把远端 127.0.0.1:8000 映射到本地 18000
# 用法： .\scripts\tunnel.ps1
# 说明：本地 8000 留给 harness 自己（uvicorn），所以隧道用 18000，避免端口打架
#       远端 vLLM 只监听回环地址，隧道是唯一可行方式（自定义服务 6006 打不通）
param(
  [string]$SshHost = $env:AUTODL_SSH_HOST,
  [string]$SshPort = $env:AUTODL_SSH_PORT,
  [int]$LocalPort = 18000,
  [int]$RemotePort = 8000
)

# 从 .env 里兜底读取（避免每次手敲 export）
$envFile = Join-Path $PSScriptRoot "..\.env"
if (Test-Path $envFile) {
  Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
      $k = $Matches[1]; $v = $Matches[2].Trim().Trim('"').Trim("'")
      if (-not [Environment]::GetEnvironmentVariable($k)) { Set-Item -Path "env:$k" -Value $v }
    }
  }
}
if (-not $SshHost) { $SshHost = $env:AUTODL_SSH_HOST }
if (-not $SshPort) { $SshPort = $env:AUTODL_SSH_PORT }

if (-not $SshHost -or -not $SshPort) {
  Write-Host "缺少 AUTODL_SSH_HOST / AUTODL_SSH_PORT，请在 .env 里填好，或传入参数：" -ForegroundColor Yellow
  Write-Host '  .\scripts\tunnel.ps1 -SshHost connect.xxx.seetacloud.com -SshPort 12345'
  exit 1
}

Write-Host "隧道：本地 $LocalPort  →  root@$SshHost  :127.0.0.1:$RemotePort  (ssh 端口 $SshPort)" -ForegroundColor Cyan
Write-Host "验证：另开终端执行  curl.exe -s http://127.0.0.1:$LocalPort/v1/models" -ForegroundColor DarkGray
Write-Host "退出：Ctrl+C" -ForegroundColor DarkGray

# -N 只做转发不执行命令，-g 允许远端主机转发，-L 本地端口映射
# 隧道半夜断过一次（exit 255，实例还活着），所以这里做自动重连：断了 5 秒后重来，Ctrl+C 退出
while ($true) {
  ssh -N -g -L "${LocalPort}:127.0.0.1:${RemotePort}" "root@$SshHost" -p $SshPort `
    -o ExitOnForwardFailure=yes `
    -o ServerAliveInterval=20 `
    -o ServerAliveCountMax=3
  $code = $LASTEXITCODE
  if ($code -eq 0) { break }
  Write-Host "隧道断开（exit $code），5 秒后重连…（Ctrl+C 退出）" -ForegroundColor Yellow
  Start-Sleep -Seconds 5
}
