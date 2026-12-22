# 오토다타 기관 입력 양식 서버 세우기 — 서버_세우기.cmd 를 더블클릭하면 이 스크립트가 실행된다.
# 하는 일: ① Node.js 확인 ② 클라우드플레어 로그인 ③ 서버 배포 ④ 양식 만들기 키 만들기·넣기 ⑤ 연결 확인
# 다시 실행해도 안전하다: 새 버전 오토다타의 서버 코드로 고쳐 올리고(기록은 그대로), 이미 있는 키는 묻고 나서만 바꾼다.
param([string]$Name = "", [switch]$DryRun)
$ErrorActionPreference = "Continue"   # npx 가 stderr 로 안내를 내도 멈추지 않게
$here = $PSScriptRoot
$config = Join-Path $here "wrangler.org.jsonc"
$env:WRANGLER_HIDE_BANNER = "true"; $env:WRANGLER_SEND_METRICS = "false"
# npx 를 cmd 로 돌려 stderr 를 합친다(PowerShell 5.1 이 stderr 줄을 빨간 오류로 감싸지 않게)
function Wr([string]$a) { cmd /c "npx --yes wrangler@4 $a 2>&1" }

function Say($t, $c = "Gray") { Write-Host $t -ForegroundColor $c }
function Step($n, $t) { Write-Host ""; Write-Host "[$n/5] $t" -ForegroundColor Green }
function Stop-Here($t) { Write-Host ""; Say $t "Red"; Write-Host ""; Read-Host "엔터를 누르면 창이 닫힙니다" | Out-Null; exit 1 }

Write-Host "=============================================" -ForegroundColor Green
Write-Host "  오토다타 — 기관 입력 양식 서버 세우기" -ForegroundColor Green
Write-Host "=============================================" -ForegroundColor Green
Say "휴대전화로 입력한 조사 기록이 모이는 서버를 기관의 클라우드플레어 계정에 세웁니다."
Say "처음에는 10~15분쯤 걸립니다. 중간에 브라우저가 열리면 안내대로 허용해 주세요."
if (-not (Test-Path $config)) { Stop-Here "이 폴더에 wrangler.org.jsonc 가 없습니다. 오토다타 압축을 푼 폴더의 '기관서버' 폴더에서 실행해 주세요." }

# 1. Node.js
Step 1 "Node.js 확인"
$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) {
  Say "Node.js 가 설치돼 있지 않습니다. 설치 페이지를 엽니다." "Yellow"
  Say "LTS(권장) 판을 받아 기본값으로 설치한 뒤, 이 창을 닫고 서버_세우기.cmd 를 다시 실행하세요." "Yellow"
  Start-Process "https://nodejs.org/ko/download"
  Stop-Here "Node.js 설치 후 다시 실행해 주세요."
}
$ver = (& node -v)
Say "Node.js $ver 확인"
if ([int]($ver.TrimStart("v").Split(".")[0]) -lt 20) { Stop-Here "Node.js 가 너무 오래된 판($ver)입니다. nodejs.org 에서 LTS 판으로 다시 설치해 주세요." }

# 2. 로그인
Step 2 "클라우드플레어 로그인 확인"
$who = (Wr "whoami" | Out-String)
if ($who -notmatch "You are logged in") {
  Say "브라우저가 열리면 기관 계정으로 로그인하고 [Allow] 를 누르세요." "Yellow"
  cmd /c "npx --yes wrangler@4 login"
  $who = (Wr "whoami" | Out-String)
  if ($who -notmatch "You are logged in") { Stop-Here "로그인하지 못했습니다. 다시 실행해 주세요." }
}
$acct = ([regex]::Match($who, "associated with the email\s+(\S+?)\.?\s")).Groups[1].Value
if ($acct) { Say "로그인된 계정: $acct" } else { Say "로그인 확인" }
Say "이 계정이 기관(팀) 계정이 맞는지 확인하세요. 다른 계정이면 창을 닫고 'npx wrangler@4 logout' 후 다시 실행합니다." "Yellow"

# 3. 서버 이름·배포
Step 3 "서버 올리기"
if (-not $Name) {
  $Name = Read-Host "서버 이름(영문 소문자·숫자·-) — 그냥 엔터면 autodata-forms"
  if (-not $Name) { $Name = "autodata-forms" }
}
$Name = $Name.Trim().ToLower()
if ($Name -notmatch "^[a-z0-9][a-z0-9-]{1,40}[a-z0-9]$") { Stop-Here "서버 이름은 영문 소문자·숫자·- 로 3~42자여야 합니다: $Name" }
$deployArgs = "deploy --config `"$config`" --name $Name"
if ($DryRun) { $deployArgs += " --dry-run" }
Wr $deployArgs | Tee-Object -Variable lines | Out-Host
$out = ($lines | Out-String)
if ($out -match "workers\.dev subdomain") {
  Start-Process "https://dash.cloudflare.com/?to=/:account/workers-and-pages"
  Stop-Here "계정에 workers.dev 주소가 아직 없습니다. 열린 화면(Workers & Pages)에서 하위 도메인(예: 기관 영문 약자)을 정한 뒤 다시 실행하세요."
}
if ($DryRun) { Say "(시험 실행 — 실제로 올리지 않았습니다)" "Yellow"; $url = "https://$Name.example.workers.dev" }
else {
  $url = ([regex]::Match($out, "https://[a-z0-9.-]+\.workers\.dev")).Value
  if (-not $url) { Stop-Here "서버를 올리지 못했습니다. 위 메시지를 담당자에게 보여 주세요." }
}
Say "서버 주소: $url" "Cyan"

# 4. 양식 만들기 키
Step 4 "양식 만들기 키"
$key = ""
$has = $false
if (-not $DryRun) { $has = ((Wr "secret list --config `"$config`" --name $Name" | Out-String) -match "PUBLISH_KEY") }
if ($has) {
  $ans = Read-Host "이미 양식 만들기 키가 있습니다. 새 키로 바꿀까요? (바꾸면 모든 PC 에 새 키를 다시 넣어야 합니다) [y/N]"
  if ($ans -notmatch "^[yY]") { Say "기존 키를 그대로 둡니다." }
  else { $has = $false }
}
if (-not $has) {
  $chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789".ToCharArray()
  $bytes = New-Object byte[] 40
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  $key = -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
  if (-not $DryRun) {
    # 콘솔이 UTF-8 이면 PowerShell 5.1 이 넘기는 값 앞에 BOM(EF BB BF)을 붙여 다른 키가 저장된다 → 넘기는 동안만 ASCII
    $enc = [Console]::InputEncoding
    try {
      [Console]::InputEncoding = [System.Text.Encoding]::ASCII
      $key | cmd /c "npx --yes wrangler@4 secret put PUBLISH_KEY --config `"$config`" --name $Name 2>&1" | Out-Null
      $putCode = $LASTEXITCODE
    } finally { [Console]::InputEncoding = $enc }
    if ($putCode -ne 0) { Stop-Here "키를 넣지 못했습니다. 다시 실행해 주세요." }
  }
  Say "새 양식 만들기 키를 만들어 서버에 넣었습니다."
}

# 5. 연결 확인 — 키를 넣고 빈 요청을 보내 '키는 맞고 내용이 없다'는 답(400)이 오면 정상
Step 5 "연결 확인"
if ($DryRun) { Say "(시험 실행 — 건너뜀)" "Yellow" }
elseif ($key) {
  # 새 키는 몇 초~1분에 걸쳐 퍼지므로 한 번 통과로는 이르다(바로 다음 요청이 403 이 되기도 한다) → 연달아 4번 통과해야 정상
  $ok = $false; $code = 0; $pass = 0; $everPass = $false
  Say "새 키가 퍼질 때까지 확인합니다(보통 30초~2분)..."
  for ($i = 0; $i -lt 30 -and -not $ok; $i++) {
    Start-Sleep -Seconds 4
    $code = 0
    try { Invoke-WebRequest -Uri "$url/api/forms" -Method Post -Headers @{ "x-publish-key" = $key } -UserAgent "AutoData-setup" -UseBasicParsing -TimeoutSec 15 -DisableKeepAlive | Out-Null }
    catch { if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode } }
    if ($code -eq 400) { $pass++; $everPass = $true } else { $pass = 0 }
    if ($pass -ge 4) { $ok = $true }
  }
  if ($ok) { Say "서버가 키를 받아들입니다. 정상입니다." "Green" }
  elseif ($code -eq 403 -and -not $everPass) { Stop-Here "서버가 키를 받아들이지 않습니다. 1~2분 뒤 다시 실행해서 '새 키로 바꿀까요?'에 y 를 입력하세요." }
  else { Say "아직 응답이 없습니다. 몇 분 뒤 오토다타 환경설정의 [연결 확인 후 저장] 으로 다시 확인해 보세요." "Yellow" }
}

Write-Host ""
Write-Host "=============================================" -ForegroundColor Green
Write-Host "  완료 — 아래 두 가지를 오토다타 환경설정 › 6 에 넣으세요" -ForegroundColor Green
Write-Host "=============================================" -ForegroundColor Green
Write-Host "  서버 주소       : $url" -ForegroundColor Cyan
if ($key) {
  Write-Host "  양식 만들기 키  : $key" -ForegroundColor Cyan
  if (-not $DryRun) { try { Set-Clipboard -Value $key; Say "  (키를 클립보드에 복사해 두었습니다 — 붙여넣기 하면 됩니다)" } catch {} }
  Say ""
  Say "  키는 이 창에서만 보입니다. 기관의 안전한 곳(비밀번호 관리 도구 등)에 보관하고," "Yellow"
  Say "  양식을 만드는 담당자에게만 따로 전하세요. 단체방·공문·공유 폴더에 올리지 마세요." "Yellow"
} else {
  Write-Host "  양식 만들기 키  : (기존 키 그대로 — 처음 세울 때 보관한 키)" -ForegroundColor Cyan
}
Write-Host ""
Read-Host "엔터를 누르면 창이 닫힙니다" | Out-Null
