# 三层连通性冒烟：本地 Ollama / AutoDL vLLM(隧道) / 云端 API
# 用法： .\scripts\smoke.ps1
$ErrorActionPreference = "Continue"

$envFile = Join-Path $PSScriptRoot "..\.env"
if (Test-Path $envFile) {
  Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
      $k = $Matches[1]; $v = $Matches[2].Trim().Trim('"').Trim("'")
      if (-not [Environment]::GetEnvironmentVariable($k)) { Set-Item -Path "env:$k" -Value $v }
    }
  }
}

$ollama = if ($env:OLLAMA_BASE_URL) { $env:OLLAMA_BASE_URL } else { "http://127.0.0.1:11434" }
$autodl = if ($env:AUTODL_BASE_URL) { $env:AUTODL_BASE_URL } else { "http://127.0.0.1:8000/v1" }
$adModel = if ($env:AUTODL_MODEL_NAME) { $env:AUTODL_MODEL_NAME } else { "qwen3-30b-a3b" }

function Step($n, $title) { Write-Host "`n=== $n) $title" -ForegroundColor Cyan }

Step 1 "Ollama 是否在跑 / 有哪些模型"
$tags = curl.exe -s --max-time 5 "$ollama/api/tags"
if (-not $tags) {
  Write-Host "  连不上 $ollama —— 先执行: ollama serve" -ForegroundColor Yellow
} else {
  ($tags | ConvertFrom-Json).models | ForEach-Object { "  - $($_.name)" }
}

Step 2 "Ollama 原生流式（应为逐块输出）"
$firstModel = $null
if ($tags) { $firstModel = (($tags | ConvertFrom-Json).models | Select-Object -First 1).name }
if ($firstModel) {
  $body = @{ model = $firstModel; stream = $true; options = @{ num_ctx = 2048 }
             messages = @(@{ role = "user"; content = "用一句话介绍你自己" }) } | ConvertTo-Json -Depth 5
  curl.exe -N --max-time 60 "$ollama/api/chat" -H "Content-Type: application/json" -d $body | Select-Object -First 3
} else {
  Write-Host "  跳过（没有本地模型，先 ollama pull deepseek-r1:7b）" -ForegroundColor Yellow
}

Step 3 "AutoDL vLLM：模型名与窗口（先看这个，再看对话）"
$models = curl.exe -s --max-time 5 "$autodl/models"
if (-not $models) {
  Write-Host "  连不上 $autodl —— 先执行: .\scripts\tunnel.ps1" -ForegroundColor Yellow
} else {
  Write-Host "  $models"
}

Step 4 "AutoDL 流式（-N 关缓冲；关思考并给足 max_tokens）"
$body = @{
  model = $adModel; stream = $true; max_tokens = 256
  chat_template_kwargs = @{ enable_thinking = $false }
  messages = @(@{ role = "user"; content = "用一句话介绍你自己" })
} | ConvertTo-Json -Depth 6
curl.exe -N --max-time 90 "$autodl/chat/completions" `
  -H "Authorization: Bearer $($env:AUTODL_API_KEY)" -H "Content-Type: application/json" -d $body |
  Select-Object -First 4

Step 5 "DeepSeek API（未配 key 则跳过）"
if (-not $env:DEEPSEEK_API_KEY) {
  Write-Host "  跳过（.env 里没有 DEEPSEEK_API_KEY）" -ForegroundColor Yellow
} else {
  $base = if ($env:DEEPSEEK_BASE_URL) { $env:DEEPSEEK_BASE_URL } else { "https://api.deepseek.com/v1" }
  $body = @{ model = "deepseek-chat"; stream = $false; max_tokens = 32
             messages = @(@{ role = "user"; content = "ping" }) } | ConvertTo-Json -Depth 5
  curl.exe -s --max-time 60 "$base/chat/completions" `
    -H "Authorization: Bearer $($env:DEEPSEEK_API_KEY)" -H "Content-Type: application/json" -d $body |
    ForEach-Object { $_.Substring(0, [Math]::Min(240, $_.Length)) }
}

Write-Host "`n判读：第 2 步逐块输出=本地原生链路通；第 4 步若停顿后整段蹦出=被代理缓冲，必须走隧道。" -ForegroundColor DarkGray
