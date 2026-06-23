$ErrorActionPreference = "Stop"
$InstallDir = "C:\Program Files\Tencent\Weixin"
$WeixinExe = Join-Path $InstallDir "Weixin.exe"
$StartPort = "30001"
$CallbackUrl = "http://127.0.0.1:18080/callback"

Get-Process | Where-Object { $_.ProcessName -like "*Weixin*" -or $_.ProcessName -eq "WeChatAppEx" } |
    Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

Start-Process -FilePath $WeixinExe -ArgumentList "StartPort=$StartPort", "CallBackURL=$CallbackUrl"
Write-Host "Weixin restarted with StartPort=$StartPort CallBackURL=$CallbackUrl"
Write-Host "Scan the QR code to log in, then run --check."
