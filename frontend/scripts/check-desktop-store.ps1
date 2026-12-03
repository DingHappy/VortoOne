param([Parameter(Mandatory)][string]$Output)

$ErrorActionPreference = 'Stop'
$directory = (Resolve-Path -LiteralPath $Output).Path
$receipt = Get-Content -LiteralPath (Join-Path $directory 'desktop-store.json') -Raw | ConvertFrom-Json
if ($receipt.channel -ne 'store-test' -or $receipt.packageName -ne 'VortoOne.StoreTest' -or
    $receipt.publisher -ne 'CN=VortoOne MSIX Test') {
    throw 'Only the disposable MSIX test package can be signed and installed by this script'
}
$source = Join-Path $directory $receipt.package
if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $receipt.sha256) {
    throw 'MSIX SHA-256 mismatch'
}
if (Get-AppxPackage -Name $receipt.packageName) {
    throw 'An MSIX with the test identity is already installed'
}
$sdk = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
$signTool = Get-ChildItem -LiteralPath $sdk -Directory |
    Where-Object Name -Match '^10\.\d+\.\d+\.\d+$' |
    Sort-Object { [version]$_.Name } -Descending |
    ForEach-Object { Join-Path $_.FullName 'x64\signtool.exe' } |
    Where-Object { Test-Path -LiteralPath $_ } |
    Select-Object -First 1
if (!$signTool) { throw 'Windows SDK SignTool not found' }

# The packaged process can virtualize writes under the user's AppData. Keep the
# smoke result on the CI workspace volume where the unpackaged test can read it.
$scratch = New-Item -ItemType Directory -Path (Join-Path $directory "smoke-$([guid]::NewGuid())")
$certificate = $null
$trustedCertificate = $null
try {
    $signed = Join-Path $scratch.FullName $receipt.package
    Copy-Item -LiteralPath $source -Destination $signed
    $certParams = @{
        Type = 'CodeSigningCert'
        Subject = $receipt.publisher
        HashAlgorithm = 'SHA256'
        KeyExportPolicy = 'NonExportable'
        CertStoreLocation = 'Cert:\CurrentUser\My'
    }
    $certificate = New-SelfSignedCertificate @certParams
    $publicCertificate = Join-Path $scratch.FullName 'store-test.cer'
    Export-Certificate -Cert $certificate -FilePath $publicCertificate | Out-Null
    $trustedCertificate = Import-Certificate -FilePath $publicCertificate -CertStoreLocation 'Cert:\LocalMachine\TrustedPeople'
    & $signTool sign /fd SHA256 /sha1 $certificate.Thumbprint $signed
    if ($LASTEXITCODE -ne 0) { throw 'Could not sign the disposable test MSIX' }

    Add-AppxPackage -Path $signed
    $installed = Get-AppxPackage -Name $receipt.packageName
    if (!$installed -or $installed.Version -ne [version]$receipt.packageVersion) {
        throw 'Installed MSIX package identity or version does not match'
    }
    $app = Join-Path $installed.InstallLocation 'vortoone.exe'
    $stdout = Join-Path $scratch.FullName 'smoke.json'
    $stderr = Join-Path $scratch.FullName 'smoke-errors.txt'
    $exitFile = Join-Path $scratch.FullName 'exit.txt'
    $command = Join-Path $scratch.FullName 'smoke.cmd'
    @"
@echo off
"$app" --check-standalone > "$stdout" 2> "$stderr"
echo %errorlevel% > "$exitFile"
"@ | Set-Content -LiteralPath $command -Encoding ASCII
    $launch = @{
        PackageFamilyName = $installed.PackageFamilyName
        AppId = 'VortoOne'
        Command = "$env:SystemRoot\System32\cmd.exe"
        Args = ('/d /c ""{0}""' -f $command)
        PreventBreakaway = $true
    }
    Invoke-CommandInDesktopPackage @launch | Out-Null
    $deadline = (Get-Date).AddSeconds(180)
    while (!(Test-Path -LiteralPath $exitFile) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
    }
    if (!(Test-Path -LiteralPath $exitFile) -or (Get-Content -LiteralPath $exitFile -Raw).Trim() -ne '0') {
        if (Test-Path -LiteralPath $stderr) { Get-Content -LiteralPath $stderr }
        throw 'Installed MSIX bootstrap failed or timed out'
    }
    $result = Get-Content -LiteralPath $stdout -Raw | ConvertFrom-Json
    if ($result.standalone -ne $true -or $result.freshProfile -ne $true -or
        $result.login -ne $true -or $result.ui -ne $true -or $result.inferenceSent -ne $false -or
        $result.msix -ne $true -or $result.nativeUpdater -ne $false) {
        throw 'Bootstrap did not complete under package identity with Store-managed updates'
    }
    Get-Content -LiteralPath $stdout
} finally {
    Get-AppxPackage -Name $receipt.packageName |
        ForEach-Object { Remove-AppxPackage -Package $_.PackageFullName -ErrorAction Continue }
    if ($trustedCertificate) {
        Remove-Item -LiteralPath "Cert:\LocalMachine\TrustedPeople\$($trustedCertificate.Thumbprint)" -ErrorAction Continue
    }
    if ($certificate) {
        Remove-Item -LiteralPath "Cert:\CurrentUser\My\$($certificate.Thumbprint)" -DeleteKey -ErrorAction Continue
    }
    Remove-Item -LiteralPath $scratch.FullName -Recurse -Force -ErrorAction Continue
}
