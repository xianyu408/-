$ErrorActionPreference = "SilentlyContinue"
$root = "C:\Program Files\Tencent\Weixin"

# 1) 杀掉所有微信进程，避免占用
Get-Process | Where-Object { $_.ProcessName -like "*Weixin*" -or $_.ProcessName -eq "WeChatAppEx" } | Stop-Process -Force
Start-Sleep -Seconds 2

# 2) 找到所有版本目录下的 WeixinUpdate.exe，禁用它
$updaters = Get-ChildItem $root -Recurse -Filter "WeixinUpdate.exe" -ErrorAction SilentlyContinue
foreach ($u in $updaters) {
    $dir = $u.DirectoryName
    $disabled = Join-Path $dir "WeixinUpdate.exe.disabled"
    try {
        Move-Item -LiteralPath $u.FullName -Destination $disabled -Force
        # 用一个空文件夹占位，阻止它被重新写成可执行文件
        New-Item -ItemType Directory -Path $u.FullName -Force | Out-Null
        # 占位目录设为只读
        attrib +R $u.FullName
        Write-Host "Disabled updater: $($u.FullName)"
    } catch {
        Write-Host "Failed to disable $($u.FullName): $_"
    }
}
if (-not $updaters) { Write-Host "No WeixinUpdate.exe found under $root" }

# 3) 防火墙阻断更新器出站（双保险，即便更新器被恢复也无法联网）
netsh advfirewall firewall delete rule name="Block WeixinUpdate" | Out-Null
foreach ($u in $updaters) {
    netsh advfirewall firewall add rule name="Block WeixinUpdate" dir=out program="$($u.FullName)" action=block enable=yes | Out-Null
}
Write-Host "Done."
