param(
    [Parameter(Mandatory)][string]$Output,
    [Parameter(Mandatory)][string]$ExeRuntime
)

$ErrorActionPreference = 'Stop'
$directory = (Resolve-Path -LiteralPath $Output).Path
$receipt = Get-Content -LiteralPath (Join-Path $directory 'desktop-store.json') -Raw | ConvertFrom-Json
if ($receipt.channel -ne 'store-test' -or $receipt.packageName -ne 'VortoOne.StoreTest' -or
    $receipt.publisher -ne 'CN=VortoOne MSIX Test') {
    throw 'Only the disposable MSIX test package can be signed and installed by this script'
}
foreach ($entry in @($receipt, $receipt.upgrade)) {
    $source = Join-Path $directory $entry.package
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $entry.sha256) {
        throw 'MSIX SHA-256 mismatch'
    }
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

function Install-TestPackage($Entry) {
    $signed = Join-Path $scratch.FullName $Entry.package
    Copy-Item -LiteralPath (Join-Path $directory $Entry.package) -Destination $signed
    & $signTool sign /fd SHA256 /sha1 $certificate.Thumbprint $signed | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Could not sign the disposable test MSIX' }
    Add-AppxPackage -Path $signed
    $installed = Get-AppxPackage -Name $receipt.packageName
    if (!$installed -or $installed.Version -ne [version]$Entry.packageVersion) {
        throw 'Installed MSIX package identity or version does not match'
    }
    return $installed
}

function Invoke-PackageCheck($Installed, [string]$Step, [string]$Script) {
    $stdout = Join-Path $scratch.FullName "$Step.json"
    $stderr = Join-Path $scratch.FullName "$Step-errors.txt"
    $exitFile = Join-Path $scratch.FullName "$Step-exit.txt"
    $command = Join-Path $scratch.FullName "$Step.cmd"
    $wrapper = Join-Path $scratch.FullName "$Step-wrapper.cmd"
    $Script | Set-Content -LiteralPath $command -Encoding ASCII
    @"
@echo off
call "$command" > "$stdout" 2> "$stderr"
echo %errorlevel% > "$exitFile"
"@ | Set-Content -LiteralPath $wrapper -Encoding ASCII
    $launch = @{
        PackageFamilyName = $Installed.PackageFamilyName
        AppId = 'VortoOne'
        Command = "$env:SystemRoot\System32\cmd.exe"
        Args = ('/d /c ""{0}""' -f $wrapper)
        PreventBreakaway = $true
    }
    Invoke-CommandInDesktopPackage @launch | Out-Null
    $deadline = (Get-Date).AddSeconds(180)
    while (!(Test-Path -LiteralPath $exitFile) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
    }
    if (!(Test-Path -LiteralPath $exitFile) -or (Get-Content -LiteralPath $exitFile -Raw).Trim() -ne '0') {
        if (Test-Path -LiteralPath $stderr) { Get-Content -LiteralPath $stderr | Out-Host }
        if (Test-Path -LiteralPath $stdout) { Get-Content -LiteralPath $stdout | Out-Host }
        throw "MSIX check failed or timed out ($Step)"
    }
    return (Get-Content -LiteralPath $stdout -Raw -Encoding UTF8 | ConvertFrom-Json)
}

try {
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
    $installed = Install-TestPackage $receipt
    $app = Join-Path $installed.InstallLocation 'vortoone.exe'
    $result = Invoke-PackageCheck $installed 'bootstrap' ('@"{0}" --check-standalone' -f $app)
    if ($result.standalone -ne $true -or $result.freshProfile -ne $true -or
        $result.login -ne $true -or $result.ui -ne $true -or $result.inferenceSent -ne $false -or
        $result.msix -ne $true -or $result.nativeUpdater -ne $false) {
        throw 'Bootstrap did not complete under package identity with Store-managed updates'
    }
    $result | ConvertTo-Json -Compress

    $sourceHome = Join-Path $scratch.FullName 'exe-home'
    $chatPath = '.vortoone/web_sessions/store-migration-fixture.json'
    $fixture = '{"transcript":["VortoOne migration fixture"]}'
    New-Item -ItemType Directory -Path (Join-Path $sourceHome '.vortoone/web_sessions') -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $sourceHome '.vortoone/ai_apps') -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $sourceHome $chatPath) -Value $fixture -Encoding ASCII
    Set-Content -LiteralPath (Join-Path $sourceHome '.vortoone/ai_apps/state.json') -Value 'fixture-only' -Encoding ASCII
    $archive = Join-Path $scratch.FullName 'workspace.tar.gz'
    $exportLog = Join-Path $scratch.FullName 'exe-export.json'
    $export = Start-Process -FilePath $ExeRuntime -ArgumentList 'home-export', ('"{0}"' -f $archive), '--move' -PassThru -Wait -NoNewWindow -WorkingDirectory $sourceHome -RedirectStandardOutput $exportLog
    $exported = Get-Content -LiteralPath $exportLog -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($export.ExitCode -ne 0 -or $exported.ok -ne $true -or $exported.moving -ne $true -or
        !(Test-Path -LiteralPath (Join-Path $sourceHome '.vortoone/moved.json'))) {
        throw 'Installed EXE runtime could not export and stop the fixture workspace'
    }

    $storeHome = '%LOCALAPPDATA%\com.vorto.vortoone\store-home\home'
    $runtime = Join-Path $installed.InstallLocation 'runtime/vortocode-runtime.exe'
    $imported = Invoke-PackageCheck $installed 'migration' @"
@echo off
if exist "$storeHome" exit /b 1
mkdir "$storeHome" || exit /b 1
cd /d "$storeHome" || exit /b 1
"$runtime" home-import "$archive"
"@
    if ($imported.ok -ne $true -or $imported.replaced -ne $false -or $imported.files -lt 1) {
        throw 'Installed MSIX runtime could not import the EXE fixture workspace'
    }

    $upgraded = Install-TestPackage $receipt.upgrade
    if ($upgraded.PackageFamilyName -ne $installed.PackageFamilyName -or $upgraded.Version -le $installed.Version) {
        throw 'MSIX update did not preserve the package family and advance the version'
    }
    $runtime = Join-Path $upgraded.InstallLocation 'runtime/vortocode-runtime.exe'
    $retained = Join-Path $scratch.FullName 'retained.tar.gz'
    $reExported = Invoke-PackageCheck $upgraded 'after-upgrade' @"
@echo off
cd /d "$storeHome" || exit /b 1
if exist ".vortoone\ai_apps\state.json" exit /b 1
"$runtime" home-export "$retained"
"@
    $chat = & tar.exe -xOf $retained $chatPath
    if ($LASTEXITCODE -ne 0 -or $reExported.ok -ne $true -or $chat -ne $fixture) {
        throw 'MSIX update did not preserve the migrated chat'
    }
    Write-Output "Installed EXE export, MSIX import, and MSIX upgrade passed ($($installed.Version) -> $($upgraded.Version))"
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
