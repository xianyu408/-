$ErrorActionPreference = "Stop"

$InstallDir = "C:\Program Files\Tencent\Weixin"
$TargetDll = Join-Path $InstallDir "version.dll"

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "This script must be run as Administrator because it writes to $InstallDir."
}

Get-Process | Where-Object { $_.ProcessName -like "*Weixin*" -or $_.ProcessName -like "*WeChat*" -or $_.ProcessName -eq "WeChatAppEx" } |
    Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

if (Test-Path -LiteralPath $TargetDll) {
    Remove-Item -LiteralPath $TargetDll -Force
    Write-Host "Removed $TargetDll"
} else {
    Write-Host "No hook DLL found at $TargetDll"
}
