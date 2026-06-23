$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Installer = Join-Path $Root ".downloads\WeChatSetup-3.9.12.51.exe"
$ExpectedSize = 285389680

if (!(Test-Path -LiteralPath $Installer)) {
    throw "Installer not found: $Installer. Run scripts\download_wechat_3_9_12_51.ps1 first."
}

$file = Get-Item -LiteralPath $Installer
if ($file.Length -ne $ExpectedSize) {
    throw "Installer is incomplete. Expected $ExpectedSize bytes, got $($file.Length). Re-run download script."
}

$signature = Get-AuthenticodeSignature -LiteralPath $Installer
if ($signature.Status -ne "Valid") {
    throw "Installer signature is not valid: $($signature.Status). Re-download before installing."
}

Write-Host "Close current Weixin/WeChat processes before installation."
Get-Process | Where-Object { $_.ProcessName -like "*Weixin*" -or $_.ProcessName -like "*WeChat*" -or $_.ProcessName -like "WeChatAppEx" } |
    Select-Object ProcessName,Id,Path

Write-Host "Starting installer. Use the installer UI to install PC WeChat 3.9.12.51."
Start-Process -FilePath $Installer -Wait

$wechatKey = "HKCU:\Software\Tencent\WeChat"
if (Test-Path $wechatKey) {
    Get-ItemProperty $wechatKey | Format-List Version,InstallPath
} else {
    Write-Warning "HKCU:\Software\Tencent\WeChat was not created. WCF may still fail to find InstallPath."
}

Write-Host "After logging in to compatible WeChat, run:"
Write-Host ".\.venv\Scripts\wechat-bot.exe --check"
