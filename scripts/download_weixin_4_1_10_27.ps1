$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$DownloadDir = Join-Path $Root ".downloads"
$Out = Join-Path $DownloadDir "weixin_4.1.10.27.exe"
$Url = "https://github.com/cscnk52/wechat-windows-versions/releases/download/v4.1.10.27/weixin_4.1.10.27.exe"
$ExpectedSize = 239441904
$ExpectedSha256 = "54203FC2B41983FA106B0AF0D67F86BEFC56CCD3DC1005D4BAB6DE8EA36B4F74"

New-Item -ItemType Directory -Force -Path $DownloadDir | Out-Null
if (Test-Path -LiteralPath $Out) {
    Remove-Item -LiteralPath $Out -Force
}

Write-Host "Downloading Weixin 4.1.10.27 to $Out"
curl.exe -L --retry 20 --retry-all-errors --retry-delay 5 --connect-timeout 30 -o $Out $Url

$file = Get-Item -LiteralPath $Out
if ($file.Length -ne $ExpectedSize) {
    throw "Download is incomplete or not the expected release asset. Expected $ExpectedSize bytes, got $($file.Length)."
}

$hash = (Get-FileHash -LiteralPath $Out -Algorithm SHA256).Hash.ToUpperInvariant()
if ($hash -ne $ExpectedSha256) {
    throw "SHA256 mismatch. Expected $ExpectedSha256, got $hash."
}

$signature = Get-AuthenticodeSignature -LiteralPath $Out
$signature | Format-List Status,StatusMessage
if ($signature.Status -ne "Valid") {
    throw "Installer signature is not valid: $($signature.Status)."
}

Write-Host "Download complete and verified: $Out"
