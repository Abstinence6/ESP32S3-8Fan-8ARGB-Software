# Build the browser-only Windows x64 Light package from this branch.

param([string]$LightVersion = "development")

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Output = Join-Path $PSScriptRoot "dist/light"
$Nwinfo = Join-Path $Output "nwinfo"
$WebAssets = Join-Path $PSScriptRoot "light/static"
$Icon = Join-Path $WebAssets "favicon.ico"
$Executable = Join-Path $Output "FanARGBLight.exe"
$Archive = Join-Path $Output "FanARGBLight-Windows.zip"
$Identity = Join-Path $Output "light-build.json"
$VersionResource = Join-Path $Output "light-version.txt"

Push-Location $Repo
try {
    python -c "import sys, sysconfig, serial, psutil, PyInstaller, esptool, cryptography, pefile, zeroconf, importlib.util; from PySide6 import QtCore, QtNetwork, QtWidgets; assert importlib.util.find_spec('soundcard'), 'SoundCard is required'; sys.exit(0 if sysconfig.get_platform() == 'win-amd64' else 'Windows x64 Python is required')"
    if ($LASTEXITCODE -ne 0) { throw "Light build prerequisites are missing; see pc_app/light/README.md" }

    New-Item -ItemType Directory -Path $Output -Force | Out-Null
    $Commit = 'unknown'
    if ($LightVersion -ne "development") {
        $Commit = git rev-parse HEAD
        if ($LASTEXITCODE -ne 0) { throw "Could not identify Light source commit" }
        $Dirty = git status --porcelain
        if ($LASTEXITCODE -ne 0 -or $Dirty) { throw "Build a release from clean committed source" }
    }
    python -m scripts.package_light_release identity $LightVersion $Commit $Identity --resource $VersionResource
    if ($LASTEXITCODE -ne 0) { throw "Could not stamp Light Windows build identity" }
    & "$PSScriptRoot/prepare_nwinfo.ps1" -OutputDirectory $Nwinfo
    python -m PyInstaller --clean --noconfirm --onedir --windowed --noupx `
        --name SensorHelper --paths $PSScriptRoot --distpath $Output `
        --specpath $Output --workpath (Join-Path $Output "build") `
        --add-data "$Nwinfo;nwinfo" --exclude-module PySide6.QtGui --exclude-module PySide6.QtWidgets `
        pc_app/sensor_helper_entry.py
    if ($LASTEXITCODE -ne 0) { throw "Light SensorHelper build failed" }

    python -m PyInstaller --clean --noconfirm --onefile --windowed --noupx `
        --name FanARGBLight --icon $Icon --version-file $VersionResource --paths $Repo --distpath $Output `
        --specpath $Output --workpath (Join-Path $Output "build") `
        --add-data "$WebAssets;pc_app/light/static" --add-data "$Nwinfo;nwinfo" `
        --add-data "$Identity;pc_app/light" --add-data "$(Join-Path $Output 'SensorHelper');SensorHelper" --collect-data esptool --collect-data soundcard `
        --collect-all zeroconf --collect-all ifaddr `
        --exclude-module monitor --exclude-module nwinfo_sensors --exclude-module sensor_helper --exclude-module autostart `
        pc_app/light/light_entry.py
    if ($LASTEXITCODE -ne 0) { throw "FanARGB Light executable build failed" }

    python -m zipfile -c $Archive $Executable
    if ($LASTEXITCODE -ne 0) { throw "FanARGB Light ZIP creation failed" }
    python -m pc_app.light.verify_bundle $Executable $Archive
    if ($LASTEXITCODE -ne 0) { throw "FanARGB Light package verification failed" }

    if ($LightVersion -ne "development") {
        python -m scripts.package_light_release windows $Executable (Join-Path $Output "release-$LightVersion")
        if ($LASTEXITCODE -ne 0) { throw "Light release is not publishable" }
    }
    Write-Host "Executable: $Executable"
    Write-Host "Branch CI archive: $Archive"
} finally {
    Pop-Location
}
