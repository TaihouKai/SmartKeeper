# SmartKeeper 一键安装 / 更新（Windows）。由仓库根目录的 setup.bat 调用；第一次是安装，以后再运行就是更新。
# 第一次：装好 Git / uv / Node（winget），问管理员密码和用哪家 AI，写配置和加密的 key，建开机自启的计划任务和防火墙规则。
# 以后：停服务器、备份数据库、拉最新代码、重新构建、再启动。配置、数据、计划任务都不动。
# 参数只给测试用；普通用户直接双击 setup.bat。
param(
    [string]$Target = (Join-Path $env:USERPROFILE "SmartKeeper"),
    [string]$ConfigDir = (Join-Path $env:APPDATA "SmartKeeper"),
    [string]$TaskName = "SmartKeeper Server",
    [int]$Port = 8000,
    [string]$Provider = "",
    [string]$ApiKey = "",
    [string]$AdminPassword = "",
    [switch]$NoShortcuts
)
$ErrorActionPreference = "Stop"
$Repo = "https://github.com/TaihouKai/SmartKeeper.git"
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = "1"

function Say([string]$zh, [string]$en) { Write-Host ""; Write-Host "== $zh / $en" -ForegroundColor Cyan }
function Fail([string]$zh, [string]$en) { Write-Host ""; Write-Host "!! $zh / $en" -ForegroundColor Red; exit 1 }
function Run([string]$exe) {
    $ErrorActionPreference = "Continue"  # 原生程序写到 stderr 的进度不算错，只看退出码
    & $exe @args
    if ($LASTEXITCODE -ne 0) { Fail "这一步出错了：$exe $args" "This step failed: $exe $args" }
}
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function Need([string]$cmd, [string]$id) {
    if (Get-Command $cmd -ErrorAction SilentlyContinue) { return }
    Say "安装 $id" "Installing $id"
    winget install --id $id -e --silent --accept-package-agreements --accept-source-agreements
    Refresh-Path
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { Fail "没装上 $id，请重启电脑后再双击 setup.bat" "Could not install $id. Restart the PC and run setup.bat again." }
}
function Save-Secret([string]$name, [securestring]$value) {
    $dir = Join-Path $ConfigDir "secrets"
    New-Item -ItemType Directory -Force $dir | Out-Null
    $value | ConvertFrom-SecureString | Set-Content (Join-Path $dir "$name.dpapi")
}
function Plain([securestring]$s) { [System.Net.NetworkCredential]::new("", $s).Password }
function Secure([string]$s) { ConvertTo-SecureString $s -AsPlainText -Force }

if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Fail "找不到 winget。请在微软商店安装「应用安装程序」（App Installer）后再试" "winget not found. Install 'App Installer' from the Microsoft Store, then try again."
}
Refresh-Path
Need git "Git.Git"

# ---- 下载的 ZIP 不能更新：把代码克隆到固定位置，再从那里运行
$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $root ".git"))) {
    if (Test-Path (Join-Path $Target ".git")) {
        Run git -C $Target pull --ff-only
    } elseif ((Test-Path $Target) -and (Get-ChildItem $Target -Force | Select-Object -First 1)) {
        Fail "$Target 已经存在且不是 SmartKeeper，请先删掉或改名" "$Target already exists and is not SmartKeeper. Delete or rename it first."
    } else {
        Say "下载 SmartKeeper 到 $Target" "Downloading SmartKeeper to $Target"
        Run git clone $Repo $Target
    }
    $passOn = @{ Target = $Target; ConfigDir = $ConfigDir; TaskName = $TaskName; Port = $Port; Provider = $Provider; ApiKey = $ApiKey; AdminPassword = $AdminPassword; NoShortcuts = $NoShortcuts }
    & (Join-Path $Target "deploy\install.ps1") @passOn
    exit $LASTEXITCODE
}

Need uv "astral-sh.uv"
Need npm "OpenJS.NodeJS.LTS"
Set-Location $root
$data = Join-Path $root "data"
$cfgPath = Join-Path $ConfigDir "server.json"
$fresh = -not (Test-Path $cfgPath)

# ---- 更新：先停服务器，备份数据库，再拉代码
if (-not $fresh) {
    Say "停止服务器" "Stopping the server"
    if (Get-ScheduledTask $TaskName -ErrorAction SilentlyContinue) { Stop-ScheduledTask $TaskName }
    Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*uvicorn*" -and $_.CommandLine -like "*$root*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -Confirm:$false }
    Start-Sleep -Seconds 2
    $cfg0 = Get-Content $cfgPath -Raw | ConvertFrom-Json
    if (Test-Path $cfg0.db_path) {
        Say "备份数据库" "Backing up the database"
        $bk = Join-Path (Split-Path -Parent $cfg0.db_path) "backups"
        New-Item -ItemType Directory -Force $bk | Out-Null
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        foreach ($s in "", "-wal", "-shm") {
            if (Test-Path "$($cfg0.db_path)$s") { Copy-Item "$($cfg0.db_path)$s" (Join-Path $bk "smartkeeper-$stamp.db$s") }
        }
        Get-ChildItem $bk | Where-Object { $_.Name -like "smartkeeper-*.db" } | Sort-Object Name -Descending | Select-Object -Skip 5 |
            ForEach-Object { Remove-Item "$($_.FullName)*" -Force }
    }
    Say "下载最新版本" "Getting the latest version"
    Run git pull --ff-only
}

Say "安装程序组件（第一次要几分钟）" "Installing components (a few minutes the first time)"
Run uv sync --frozen --no-dev
Set-Location (Join-Path $root "frontend")
Run npm.cmd ci --no-audit --no-fund
Run npm.cmd run build
Set-Location $root

# ---- 第一次：问三个问题，写配置
if ($fresh) {
    if (-not $Provider) {
        Say "用哪家 AI？" "Which AI service?"
        Write-Host "  1 = Claude (Anthropic)"
        Write-Host "  2 = ChatGPT (OpenAI)"
        Write-Host "  3 = DeepSeek"
        do { $Provider = (Read-Host "输入 1、2 或 3 / Type 1, 2 or 3").Trim() } until ($Provider -in "1", "2", "3")
    }
    $key = if ($ApiKey) { Secure $ApiKey } else { Read-Host "粘贴这家 AI 的 API key 后按回车 / Paste the API key and press Enter" -AsSecureString }
    if (-not $AdminPassword) {
        do {
            $a = Plain (Read-Host "设一个管理员密码 / Choose an admin password" -AsSecureString)
            $b = Plain (Read-Host "再输一遍 / Type it again" -AsSecureString)
            if ($a -ne $b -or -not $a) { Write-Host "两次不一样或为空，请重输 / They differ or are empty, try again" -ForegroundColor Yellow }
        } until ($a -eq $b -and $a)
        $AdminPassword = $a
    }
    $env:SMARTKEEPER_SETUP_PASSWORD = $AdminPassword
    $ErrorActionPreference = "Continue"
    $hash = uv run --no-dev python -c "import os; from smartkeeper.web import hash_password; print(hash_password(os.environ['SMARTKEEPER_SETUP_PASSWORD']))"
    Remove-Item Env:SMARTKEEPER_SETUP_PASSWORD
    $ErrorActionPreference = "Stop"
    if ($LASTEXITCODE -ne 0 -or -not $hash) { Fail "生成密码失败" "Could not set the password" }

    $cfg = [ordered]@{
        db_path = Join-Path $data "smartkeeper.db"
        maps_dir = Join-Path $data "maps"
        scenarios_dir = Join-Path $data "scenarios"
        port = $Port
        admin_password_hash = "$hash".Trim()
    }
    switch ($Provider) {
        "1" { Save-Secret "anthropic" $key; $cfg.judge_provider = "anthropic"; $cfg.judge_model = "claude-opus-5-5"; $cfg.writer_provider = "anthropic"; $cfg.writer_model = "claude-opus-5-5" }
        "2" { Save-Secret "openai" $key; $cfg.judge_provider = "openai"; $cfg.judge_model = "gpt-6.2-sol"; $cfg.writer_provider = "openai"; $cfg.writer_model = "gpt-6-luna" }
        "3" {
            Save-Secret "deepseek" $key; $cfg.judge_provider = "openai_compat"; $cfg.judge_model = "deepseek-v4-pro"; $cfg.writer_provider = "openai_compat"; $cfg.writer_model = "deepseek-flash"
            $cfg.openai_base_url = "https://api.deepseek.com"; $cfg.openai_key_secret = "deepseek"
        }
    }
    $rand = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($rand)
    Save-Secret "session_secret" (Secure ([Convert]::ToBase64String($rand)))
    New-Item -ItemType Directory -Force (Split-Path -Parent $cfgPath) | Out-Null
    $cfg | ConvertTo-Json | Set-Content $cfgPath -Encoding UTF8
}
$cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json

# ---- 自带的地图和剧本：只补上还没有的，已有的不覆盖
foreach ($pair in @(@("maps", $cfg.maps_dir), @("scenarios", $cfg.scenarios_dir))) {
    $from = Join-Path $root $pair[0]
    Get-ChildItem $from -Recurse -File | ForEach-Object {
        $to = Join-Path $pair[1] $_.FullName.Substring($from.Length + 1)
        if (-not (Test-Path $to)) { New-Item -ItemType Directory -Force (Split-Path -Parent $to) | Out-Null; Copy-Item $_.FullName $to }
    }
}

# ---- 开机（登录）自动启动，崩了自动重启
if (-not (Get-ScheduledTask $TaskName -ErrorAction SilentlyContinue)) {
    Say "设置开机自动启动" "Setting up auto-start"
    $act = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $root `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$root\deploy\start_server.ps1`" -ConfigDir `"$ConfigDir`""
    $trg = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $set = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TaskName -Action $act -Trigger $trg -Settings $set | Out-Null
}

# ---- 让局域网里的其他电脑能连上（会弹一次管理员确认，点「是」）
$rule = "SmartKeeper $($cfg.port)"
if (-not (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue)) {
    Say "打开防火墙端口 $($cfg.port)（请在弹出的窗口点「是」）" "Opening firewall port $($cfg.port) (click 'Yes' in the popup)"
    $cmd = "New-NetFirewallRule -DisplayName '$rule' -Direction Inbound -Protocol TCP -LocalPort $($cfg.port) -Action Allow"
    try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "-NoProfile", "-Command", $cmd }
    catch { Write-Host "没开成，只有这台电脑能用 / Skipped: only this PC can connect" -ForegroundColor Yellow }
}

Say "启动服务器" "Starting the server"
Start-ScheduledTask $TaskName
$up = $false
foreach ($i in 1..180) {
    try { if ((Invoke-WebRequest "http://127.0.0.1:$($cfg.port)/api/health" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200) { $up = $true; break } } catch { }
    Start-Sleep -Seconds 1
}
if (-not $up) { Fail "服务器没起来。日志在 $(Split-Path -Parent $cfg.db_path)\server.log" "The server did not start. See $(Split-Path -Parent $cfg.db_path)\server.log" }

# 用这台电脑在局域网里的地址（不用 localhost）：玩家链接取的是管理员打开后台时的地址，localhost 发给别人打不开
$lan = Get-NetIPConfiguration -ErrorAction SilentlyContinue |
    Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" } | Select-Object -First 1
$addr = if ($lan) { "http://$($lan.IPv4Address[0].IPAddress):$($cfg.port)" } else { "http://localhost:$($cfg.port)" }

if (-not $NoShortcuts) {
    $desk = [Environment]::GetFolderPath("Desktop")
    Set-Content (Join-Path $desk "SmartKeeper.url") "[InternetShortcut]`r`nURL=$addr/admin"
    $lnk = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desk "SmartKeeper Update.lnk"))
    $lnk.TargetPath = Join-Path $root "setup.bat"
    $lnk.WorkingDirectory = $root
    $lnk.Save()
}

Write-Host ""
Write-Host "好了！/ Done!" -ForegroundColor Green
Write-Host "  管理后台 / Admin page: $addr/admin"
Write-Host "  朋友（同一个网络）用 / Friends on the same network: $addr"
if (-not $NoShortcuts) { Start-Process "$addr/admin" }
