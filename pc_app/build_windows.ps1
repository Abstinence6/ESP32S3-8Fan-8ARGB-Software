# Build a standalone Windows desktop executable (Python 3.11+).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
py -3 ../scripts/stamp_version.py --component windows
if ($LASTEXITCODE -ne 0) { throw "Build identity injection failed" }
py -3 -m pip install -r requirements.txt pyinstaller
& "$PSScriptRoot/prepare_nwinfo.ps1" -OutputDirectory "$PSScriptRoot/dist/nwinfo"
py -3 -m PyInstaller --clean --noconfirm --onedir --windowed --paths $PSScriptRoot --add-data "$PSScriptRoot/dist/nwinfo;nwinfo" --name SensorHelper sensor_helper_entry.py
if ($LASTEXITCODE -ne 0) { throw "Sensor helper build failed" }
py -3 app_icon.py dist/fanargb.ico
if ($LASTEXITCODE -ne 0) { throw "Application icon build failed" }
py -3 -m PyInstaller --icon "$PSScriptRoot/dist/fanargb.ico" --add-data "$PSScriptRoot/assets/fanargb.svg;assets" --clean --noconfirm --onefile --windowed --paths $PSScriptRoot --add-data "$PSScriptRoot/dist/nwinfo;nwinfo" --add-data "$PSScriptRoot/dist/SensorHelper;SensorHelper" --collect-all esptool --collect-all soundcard --name FanARGBControl main.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }
py -3 verify_windows_bundle.py dist/FanARGBControl.exe dist/SensorHelper
if ($LASTEXITCODE -ne 0) { throw "Windows bundle validation failed" }
Write-Host "Executable: $PSScriptRoot\dist\FanARGBControl.exe"
Write-Host "Protected helper payload: $PSScriptRoot\dist\SensorHelper"
