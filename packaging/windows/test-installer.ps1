# Check the actual installer, including an update and its uninstaller.
# Refuse to replace an installed copy; preserve any source-checkout shortcut/autostart.
param([string]$Installer)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$version = (Get-Content (Join-Path $PSScriptRoot 'VERSION') -Raw).Trim()
if (-not $Installer) {
    $Installer = Join-Path $root "dist\ExtendX-Setup-$version.exe"
}
$Installer = (Resolve-Path -LiteralPath $Installer).Path
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{B21C3ED5-0154-4C7E-9D45-F0CEF999353F}_is1'
if (Test-Path -LiteralPath $uninstallKey) {
    throw 'ExtendX is already installed. Run this check on a machine without an installed copy.'
}

$testRoot = Join-Path $root ('build\installer-test-' + [guid]::NewGuid().ToString('N'))
$installDir = Join-Path $testRoot 'ExtendX with spaces'
New-Item -ItemType Directory -Path $testRoot -Force | Out-Null
$link = Join-Path ([Environment]::GetFolderPath('Programs')) 'ExtendX.lnk'
$savedLink = if (Test-Path -LiteralPath $link) { [IO.File]::ReadAllBytes($link) }
$runKey = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Software\Microsoft\Windows\CurrentVersion\Run')
$savedRun = $runKey.GetValue('ExtendX', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
$savedRunKind = if ($null -ne $savedRun) { $runKey.GetValueKind('ExtendX') }
$uninstaller = Join-Path $installDir 'unins000.exe'

function Install-Package([string]$logName) {
    $process = Start-Process -FilePath $Installer -ArgumentList @(
        '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-',
        ('/DIR="' + $installDir + '"'), ('/LOG="' + (Join-Path $testRoot $logName) + '"')
    ) -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Installer failed with exit code $($process.ExitCode). See $testRoot" }
}

function Uninstall-Package {
    $process = Start-Process -FilePath $uninstaller -ArgumentList @(
        '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
        ('/LOG="' + (Join-Path $testRoot 'uninstall.log') + '"')
    ) -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Uninstaller failed with exit code $($process.ExitCode). See $testRoot" }
}

try {
    Install-Package 'install.log'
    $installedVersion = (Get-ItemProperty -LiteralPath $uninstallKey).DisplayVersion
    if ($installedVersion -ne $version) { throw "Wrong installed version: $installedVersion" }
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    if ($shortcut.TargetPath -ne (Join-Path $installDir 'runtime\pythonw.exe') -or
        $shortcut.Arguments -ne ('"' + (Join-Path $installDir 'host\extendx_ui.py') + '"') -or
        $shortcut.IconLocation -ne ((Join-Path $installDir 'packaging\windows\extendx.ico') + ',0')) {
        throw 'The Start menu shortcut has the wrong executable, arguments or icon.'
    }

    $python = Join-Path $installDir 'runtime\python.exe'
    $probe = @'
import os, subprocess, extendx_ui, extendx_windows, extendx_setup, cryptography, imageio_ffmpeg
assert os.path.isfile(extendx_ui.PAGE) and os.path.isfile(extendx_ui.WINDOWS_ICON)
subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-version'], check=True, stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
print('Installed runtime and FFmpeg work without system Python.')
'@
    Push-Location $testRoot
    try {
        & $python -I -B -c $probe
        if ($LASTEXITCODE -ne 0) { throw 'The installed runtime failed its startup check.' }
    } finally { Pop-Location }

    $obsolete = Join-Path $installDir 'host\obsolete-test.py'
    Set-Content -LiteralPath $obsolete -Value '# An old version removed this file.'
    Install-Package 'upgrade.log'
    if (Test-Path -LiteralPath $obsolete) { throw 'Updating left obsolete application files behind.' }
    & $python -I -B -c 'import extendx_ui; extendx_ui.set_autostart(True)'
    if ($LASTEXITCODE -ne 0 -or $null -eq $runKey.GetValue('ExtendX')) {
        throw 'The installed app could not register Start When I Log In.'
    }

    Uninstall-Package
    if ((Test-Path -LiteralPath $uninstallKey) -or (Test-Path -LiteralPath $link) -or
        (Test-Path -LiteralPath (Join-Path $installDir 'runtime')) -or
        $null -ne $runKey.GetValue('ExtendX')) {
        throw 'Uninstall left the app, shortcut, registry entry or autostart entry behind.'
    }
    Write-Output 'Installer checks passed: install, shortcut/icon, bundled runtime, update and uninstall.'
    Write-Output "Logs: $testRoot"
} finally {
    try {
        if (Test-Path -LiteralPath $uninstallKey) {
            if (Test-Path -LiteralPath $uninstaller) { Uninstall-Package }
        }
    } finally {
        if ($null -ne $savedLink) { [IO.File]::WriteAllBytes($link, $savedLink) }
        if ($null -ne $savedRun) {
            $runKey.SetValue('ExtendX', $savedRun, $savedRunKind)
        } else {
            $runKey.DeleteValue('ExtendX', $false)
        }
        $runKey.Dispose()
    }
}
