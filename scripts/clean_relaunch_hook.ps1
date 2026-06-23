$ErrorActionPreference = "SilentlyContinue"
Get-Process | Where-Object { $_.ProcessName -like "*Weixin*" -or $_.ProcessName -eq "WeChatAppEx" } | Stop-Process -Force
Start-Sleep -Seconds 4
$exe = "C:\Program Files\Tencent\Weixin\Weixin.exe"
Start-Process -FilePath $exe -ArgumentList "StartPort=30001","CallBackURL=http://127.0.0.1:18080/callback"
Start-Sleep -Seconds 6
