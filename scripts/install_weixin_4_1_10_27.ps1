$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Installer = Join-Path $Root ".downloads\weixin_4.1.10.27.exe"
$ExpectedSha256 = "54203FC2B41983FA106B0AF0D67F86BEFC56CCD3DC1005D4BAB6DE8EA36B4F74"

if (!(Test-Path -LiteralPath $Installer)) {
    throw "Installer not found. Run scripts\download_weixin_4_1_10_27.ps1 first."
}

$hash = (Get-FileHash -LiteralPath $Installer -Algorithm SHA256).Hash.ToUpperInvariant()
if ($hash -ne $ExpectedSha256) {
    throw "Refusing to install: SHA256 mismatch. Expected $ExpectedSha256, got $hash."
}

$signature = Get-AuthenticodeSignature -LiteralPath $Installer
if ($signature.Status -ne "Valid") {
    throw "Refusing to install: signature is $($signature.Status)."
}

Write-Host "Close Weixin before continuing."
Get-Process | Where-Object { $_.ProcessName -like "*Weixin*" -or $_.ProcessName -like "*WeChat*" } |
    Select-Object ProcessName,Id,Path

Write-Host "Starting verified Weixin 4.1.10.27 installer."
Start-Process -FilePath $Installer -Wait
