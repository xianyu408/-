$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Log = Join-Path $Root "data\live_bot_restart.log"
$Err = Join-Path $Root "data\live_bot_restart.err.log"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    $script = "-NoExit -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    Start-Process -FilePath "powershell.exe" -ArgumentList $script -Verb RunAs
    Write-Host "Requested administrator PowerShell. Confirm the UAC prompt, then watch the new window."
    exit 0
}

Get-CimInstance Win32_Process |
    Where-Object { $_.Name -like "python*" -and $_.CommandLine -match "wechat_bot\.cli" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

New-Item -ItemType Directory -Force -Path (Join-Path $Root "data") | Out-Null
Remove-Item -LiteralPath $Log,$Err -Force -ErrorAction SilentlyContinue

Set-Location $Root
$env:PYTHONUNBUFFERED = "1"
Start-Process -FilePath $Python `
    -ArgumentList "-m","wechat_bot.cli" `
    -WorkingDirectory $Root `
    -RedirectStandardOutput $Log `
    -RedirectStandardError $Err `
    -WindowStyle Hidden

Start-Sleep -Seconds 8
Get-CimInstance Win32_Process |
    Where-Object { $_.Name -like "python*" -and $_.CommandLine -match "wechat_bot\.cli" } |
    Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine |
    Format-List

Write-Host "`n--- latest log ---"
Get-Content -Path $Err -Encoding utf8 -Tail 80 -ErrorAction SilentlyContinue
