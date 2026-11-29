# Build the embedded NWinfo CLI from the pinned upstream source asInvoker.
# The official v1.6.6 CLI requires Administrator even with --driver=NONE.
# Keep verified upstream vendor DLLs/resources. Never modify a signed binary,
# Windows access controls, driver ACLs, or UAC policy.
param(
    [string]$OutputDirectory = (Join-Path $PSScriptRoot "dist\nwinfo")
)
$ErrorActionPreference = "Stop"
$Url = "https://github.com/a1ive/nwinfo/releases/download/v1.6.6/NWinfoLite.zip"
$ExpectedSha256 = "ecac2433c5157a0dbc7263fc13c19f75631403b461cc4bf0ede260e8fdaed904"
$SourceCommit = "913faf7eee1340c6d97282b7d4c248db9280c6d4"
$source = Join-Path ([System.IO.Path]::GetTempPath()) ("fanargb-nwinfo-" + [guid]::NewGuid().ToString("N"))

$OutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
$archive = Join-Path ([System.IO.Path]::GetTempPath()) "FanARGB-NWinfoLite-v1.6.6.zip"
try {
    Invoke-WebRequest -Uri $Url -OutFile $archive -UseBasicParsing
    $actual = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $ExpectedSha256) {
        throw "NWinfo SHA256 mismatch: expected $ExpectedSha256, actual $actual"
    }
    if (Test-Path $OutputDirectory) {
        Remove-Item -LiteralPath $OutputDirectory -Recurse -Force
    }
    New-Item -Path $OutputDirectory -ItemType Directory -Force | Out-Null
    Expand-Archive -LiteralPath $archive -DestinationPath $OutputDirectory -Force
    $cli = Get-ChildItem -LiteralPath $OutputDirectory -Recurse -File |
        Where-Object { $_.Name -ieq "nwinfo.exe" } |
        Select-Object -First 1
    if (-not $cli) {
        throw "NWinfoLite archive did not contain nwinfo.exe"
    }

    # Rebuild only the console application and its project dependencies.
    # The manifest is a build setting, not a runtime compatibility shim.
    if (-not (Get-Command msbuild.exe -ErrorAction SilentlyContinue)) {
        throw "MSBuild (Visual Studio C++ v145 tools) must be available on PATH."
    }
    if (-not (Get-Command nuget.exe -ErrorAction SilentlyContinue)) {
        throw "NuGet CLI must be available on PATH."
    }
    New-Item -ItemType Directory -Path $source | Out-Null
    git -C $source init -q
    if ($LASTEXITCODE -ne 0) { throw "NWinfo git init failed" }
    git -C $source remote add origin https://github.com/a1ive/nwinfo.git
    git -C $source fetch --depth 1 origin $SourceCommit
    if ($LASTEXITCODE -ne 0) { throw "NWinfo source fetch failed" }
    git -C $source checkout --detach FETCH_HEAD
    if ($LASTEXITCODE -ne 0 -or (git -C $source rev-parse HEAD).Trim() -ne $SourceCommit) {
        throw "NWinfo source revision mismatch"
    }
    git -C $source submodule update --init --recursive
    if ($LASTEXITCODE -ne 0) { throw "NWinfo dependency checkout failed" }
    $project = Join-Path $source "nwinfo.vcxproj"
    $xml = Get-Content -LiteralPath $project -Raw
    $old = "<UACExecutionLevel>RequireAdministrator</UACExecutionLevel>"
    if ([regex]::Matches($xml, [regex]::Escape($old)).Count -ne 6) {
        throw "Unexpected NWinfo manifest configuration"
    }
    $xml.Replace($old, "<UACExecutionLevel>AsInvoker</UACExecutionLevel>") |
        Set-Content -LiteralPath $project -Encoding utf8
    Push-Location $source
    try {
        nuget restore nwinfo.sln -NonInteractive
        if ($LASTEXITCODE -ne 0) { throw "NWinfo NuGet restore failed" }
        msbuild nwinfo.sln /t:nwinfo /m /p:Configuration=Release /p:Platform=x64 /verbosity:minimal
        if ($LASTEXITCODE -ne 0) { throw "NWinfo user-mode CLI build failed" }
    } finally {
        Pop-Location
    }
    $built = Join-Path $source "x64\Release\nwinfo.exe"
    if (-not (Test-Path -LiteralPath $built -PathType Leaf)) {
        throw "NWinfo user-mode build did not produce nwinfo.exe"
    }
    Copy-Item -LiteralPath $built -Destination $cli.FullName -Force
    python (Join-Path $PSScriptRoot "verify_nwinfo_manifest.py") $cli.FullName
    if ($LASTEXITCODE -ne 0) { throw "NWinfo manifest validation failed" }
    # The onefile build retains only one sensor CLI. Do not bundle the
    # upstream GUI or x86 CLI that still require administrator privileges.
    Get-ChildItem -LiteralPath $OutputDirectory -Recurse -File |
        Where-Object { $_.Name -in @("gnwinfo.exe", "gnwinfox86.exe", "nwinfox86.exe") } |
        Remove-Item -Force

    # Exclude unneeded alternative monitoring providers: LHM is NOT bundled
    # or used. Keep vendor's CPU/GPU/SMART drivers and CLI files in place.
    Get-ChildItem -LiteralPath $OutputDirectory -Recurse -File |
        Where-Object { $_.Name -match '^(liblhm|LibreHardwareMonitorLib|OpenHardwareMonitorLib)\.(dll|exe)$' } |
        Remove-Item -Force
    Write-Host ("Verified NWinfo v1.6.6 source build (asInvoker), executable: " + $cli.FullName)
    Get-ChildItem -LiteralPath $OutputDirectory -Recurse -File |
        Select-Object FullName,Length | Format-Table | Out-String | Write-Host
}
finally {
    if (Test-Path $archive) { Remove-Item -LiteralPath $archive -Force }
    if (Test-Path $source) { Remove-Item -LiteralPath $source -Recurse -Force }
}
