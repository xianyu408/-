$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$HookDll = Join-Path $Root ".downloads\aixed-WeChat-Hook-v4.1.10.27-version.dll"
$InstallDir = "C:\Program Files\Tencent\Weixin"
$WeixinExe = Join-Path $InstallDir "Weixin.exe"
$TargetDll = Join-Path $InstallDir "version.dll"
$ExpectedWeixinVersion = "4.1.10.27"
$ExpectedHookSha256 = "5ABB5002BCD221F70973BA3D8D2B413BB40543EF83F42CBC3D9F9905972DCF51"
$CallbackUrl = "http://127.0.0.1:18080/callback"
$StartPort = "30001"

function Assert-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "This script must be run as Administrator because it writes to $InstallDir."
    }
}

Assert-Admin

if (!(Test-Path -LiteralPath $WeixinExe)) {
    throw "Weixin.exe not found: $WeixinExe"
}

$version = (Get-Item -LiteralPath $WeixinExe).VersionInfo.FileVersion
if ($version -ne $ExpectedWeixinVersion) {
    throw "Weixin version mismatch. Expected $ExpectedWeixinVersion, got $version."
}

if (!(Test-Path -LiteralPath $HookDll)) {
    throw "Hook DLL not found: $HookDll"
}

$hash = (Get-FileHash -LiteralPath $HookDll -Algorithm SHA256).Hash.ToUpperInvariant()
if ($hash -ne $ExpectedHookSha256) {
    throw "Hook DLL SHA256 mismatch. Expected $ExpectedHookSha256, got $hash."
}

Get-Process | Where-Object { $_.ProcessName -like "*Weixin*" -or $_.ProcessName -like "*WeChat*" -or $_.ProcessName -eq "WeChatAppEx" } |
    Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

if (Test-Path -LiteralPath $TargetDll) {
    $backup = Join-Path $InstallDir ("version.dll.bak." + (Get-Date -Format "yyyyMMddHHmmss"))
    Copy-Item -LiteralPath $TargetDll -Destination $backup -Force
    Write-Host "Backed up existing version.dll to $backup"
}

Copy-Item -LiteralPath $HookDll -Destination $TargetDll -Force
$installedHash = (Get-FileHash -LiteralPath $TargetDll -Algorithm SHA256).Hash.ToUpperInvariant()
if ($installedHash -ne $ExpectedHookSha256) {
    throw "Installed version.dll hash mismatch."
}

Write-Host "Installed hook DLL: $TargetDll"
Write-Host "Starting Weixin with StartPort=$StartPort and CallBackURL=$CallbackUrl"
Start-Process -FilePath $WeixinExe -ArgumentList "StartPort=$StartPort", "CallBackURL=$CallbackUrl"
Write-Host "After Weixin is logged in, run:"
Write-Host ".\.venv\Scripts\wechat-bot.exe --check"
