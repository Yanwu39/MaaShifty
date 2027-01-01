param(
    [switch]$IncludeImages,
    [switch]$SkipCheck
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Adb = Join-Path $RepoRoot ".local-build\android-sdk\platform-tools\adb.exe"
$RemotePi = "/storage/emulated/0/Android/data/com.aliothmoon.maafw.nikke/files/pi"

if (-not (Test-Path $Adb)) {
    throw "ADB not found at $Adb"
}

if (-not $SkipCheck) {
    Write-Host "[1/3] Running pipeline validation..."
    python (Join-Path $RepoRoot "scripts\inject_anti_detect.py") --check
    if ($LASTEXITCODE -ne 0) {
        throw "Pipeline validation failed!"
    }
}

Write-Host "[2/3] Checking ADB device..."
$devices = (& $Adb devices) -join "`n"
if ($devices -notmatch "\tdevice(\r|\n|$)") {
    throw "No authorized ADB device found:`n$devices"
}

Write-Host "[3/3] Hot-pushing interface.json & pipelines to phone..."
& $Adb push (Join-Path $RepoRoot "interface.json") "$RemotePi/interface.json"
if ($LASTEXITCODE -ne 0) { throw "Failed to push interface.json" }

& $Adb shell "mkdir -p $RemotePi/resource/base/pipeline && rm -f $RemotePi/resource/base/pipeline/*.json"
$pipelineFiles = Get-ChildItem (Join-Path $RepoRoot "resource\base\pipeline\*.json")
foreach ($f in $pipelineFiles) {
    & $Adb push $f.FullName "$RemotePi/resource/base/pipeline/$($f.Name)" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Failed to push $($f.Name)" }
}
Write-Host "  Pushed $($pipelineFiles.Count) pipeline JSON files."

if ($IncludeImages) {
    Write-Host "  Syncing resource/base/image/ ..."
    & $Adb push (Join-Path $RepoRoot "resource\base\image") "$RemotePi/resource/base/" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Failed to push image directory" }
    Write-Host "  Images synced."
}

# Trigger MaaRunner.kt hot-reload without restarting app or virtual display
& $Adb shell "date +%s > $RemotePi/.hotreload"
if ($LASTEXITCODE -ne 0) { throw "Failed to update .hotreload stamp" }

Write-Host "Done! Hot-reload triggered. Re-run the task directly in MaaShifty (no APK reinstall or app restart needed)."
