$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$DownloadDir = Join-Path $Root ".downloads"
$Out = Join-Path $DownloadDir "WeChatSetup-3.9.12.51.exe"
$Url = "https://github.com/lich0821/WeChatFerry/releases/download/v39.5.2/WeChatSetup-3.9.12.51.exe"
$ExpectedSize = 285389680

New-Item -ItemType Directory -Force -Path $DownloadDir | Out-Null

if (Test-Path -LiteralPath $Out) {
    Remove-Item -LiteralPath $Out -Force
}

Write-Host "Downloading WeChat 3.9.12.51 to $Out"
curl.exe --location-trusted --http1.1 --retry 20 --retry-all-errors --retry-delay 5 --connect-timeout 30 -o $Out $Url

$file = Get-Item -LiteralPath $Out
Write-Host "Downloaded bytes: $($file.Length)"
if ($file.Length -ne $ExpectedSize) {
    throw "Download is incomplete. Expected $ExpectedSize bytes, got $($file.Length). Delete the file and re-run this script."
}

Get-FileHash -LiteralPath $Out -Algorithm SHA256 | Format-List
$signature = Get-AuthenticodeSignature -LiteralPath $Out
$signature | Format-List Status,StatusMessage
if ($signature.Status -ne "Valid") {
    throw "Installer signature is not valid: $($signature.Status). Do not run this installer."
}
Write-Host "Download complete. Installer: $Out"
