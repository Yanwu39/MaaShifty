<#
.SYNOPSIS
    MaaShifty 纯本地隔离一键打包 APK 脚本（零改动其他工作区）。
.DESCRIPTION
    使用 .local-build/ 下完全独立的 JDK 17、MinGit、Android SDK、Gradle 缓存与 MaaFwApp 源码，
    自动执行流程静态校验、同步资源并编译输出可安装的 APK 到 dist/ 目录。
.EXAMPLE
    # 默认构建 arm64-v8a Debug APK（自带调试签名，可直接安装到手机）
    .\scripts\build_local_apk.ps1

    # 构建前重新随机化节点交互延迟
    .\scripts\build_local_apk.ps1 -ReRandomizeDelays

    # 构建完成后自动通过 adb 安装到已连接的手机
    .\scripts\build_local_apk.ps1 -Install
#>
param(
    [ValidateSet("debug", "release")]
    [string]$BuildType = "debug",

    [ValidateSet("arm64-v8a", "universal")]
    [string]$Abi = "arm64-v8a",

    [switch]$ReRandomizeDelays,
    [switch]$Install
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BuildRoot = Join-Path $RepoRoot ".local-build"
$JdkHome = Join-Path $BuildRoot "jdk17"
$MinGitBin = Join-Path $BuildRoot "mingit\cmd"
$SdkHome = Join-Path $BuildRoot "android-sdk"
$AndroidUserHome = Join-Path $BuildRoot "android-home"
$GradleUserHome = Join-Path $BuildRoot "gradle-home"
$MaaFwAppDir = Join-Path $BuildRoot "maafwapp"
$ProfilePath = (Join-Path $RepoRoot "pi-profile.yaml") -replace "\\", "/"
$DistDir = Join-Path $RepoRoot "dist"

foreach ($req in @($JdkHome, $SdkHome, $MaaFwAppDir)) {
    if (-not (Test-Path $req)) {
        throw "缺少隔离构建组件：$req。请先完成本地隔离环境初始化。"
    }
}

# 1. Pipeline 静态规范校验（可选重新随机化延迟）
Push-Location $RepoRoot
try {
    if ($ReRandomizeDelays) {
        Write-Host "[1/4] 重新随机化节点交互延迟..." -ForegroundColor Cyan
        python scripts/inject_anti_detect.py --re-randomize
        if ($LASTEXITCODE -ne 0) { throw "延迟随机化失败" }
    }
    Write-Host "[1/4] 执行 Pipeline 规范巡检..." -ForegroundColor Cyan
    python scripts/inject_anti_detect.py --check
    if ($LASTEXITCODE -ne 0) { throw "Pipeline 规范巡检未通过，已中止打包" }
} finally {
    Pop-Location
}

# 2. 注入隔离环境变量（不污染系统环境与其他工作区）
$env:JAVA_HOME = $JdkHome
$env:ANDROID_HOME = $SdkHome
$env:ANDROID_SDK_ROOT = $SdkHome
$env:ANDROID_USER_HOME = $AndroidUserHome
$env:GRADLE_USER_HOME = $GradleUserHome
$env:PATH = "$JdkHome\bin;$MinGitBin;$SdkHome\platform-tools;$env:PATH"

# 自动同步 Windows 系统代理到隔离的 GRADLE_USER_HOME 与 GRADLE_OPTS（避免 Gradle Wrapper/Daemon 超时）
New-Item -ItemType Directory -Force -Path $GradleUserHome | Out-Null
$gradleUserPropsPath = Join-Path $GradleUserHome "gradle.properties"
$proxyReg = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue
$proxyHost = $null
$proxyPort = $null
if ($proxyReg -and $proxyReg.ProxyEnable -eq 1 -and $proxyReg.ProxyServer) {
    $rawProxy = ($proxyReg.ProxyServer -split ';' | Where-Object { $_ -notmatch '^socks=' } | Select-Object -First 1)
    $rawProxy = $rawProxy -replace '^(https?=|http://|https://)', ''
    if ($rawProxy -match '^([^:]+):(\d+)$') {
        $proxyHost = $Matches[1]
        $proxyPort = $Matches[2]
    }
}
if ($proxyHost -and $proxyPort) {
    Write-Host "[PROXY] 检测到系统代理 ${proxyHost}:${proxyPort}，已注入隔离 Gradle 配置" -ForegroundColor DarkGray
    $proxyProps = @(
        "systemProp.http.proxyHost=$proxyHost"
        "systemProp.http.proxyPort=$proxyPort"
        "systemProp.https.proxyHost=$proxyHost"
        "systemProp.https.proxyPort=$proxyPort"
    )
    Set-Content -Path $gradleUserPropsPath -Value ($proxyProps -join "`n") -Encoding ASCII
    $env:GRADLE_OPTS = "-Dhttp.proxyHost=$proxyHost -Dhttp.proxyPort=$proxyPort -Dhttps.proxyHost=$proxyHost -Dhttps.proxyPort=$proxyPort"
} elseif (Test-Path $gradleUserPropsPath) {
    Remove-Item -LiteralPath $gradleUserPropsPath -Force
}

# 3. 统一应用 MaaShifty 对 MaaFwApp 的补丁、自定义动作与定制预览界面/谢芙蒂资源（与 GitHub Actions 共用同一脚本）
python (Join-Path $RepoRoot "scripts\apply_maafwapp_patches.py") --repo-root $RepoRoot --maafwapp-dir $MaaFwAppDir --git (Join-Path $MinGitBin "git.exe")
if ($LASTEXITCODE -ne 0) { throw "MaaFwApp 补丁与定制资源同步失败，已中止打包" }

# 4. 生成 MaaFwApp 的 local.properties（指向本仓库 pi-profile.yaml，并写入递增版本号防覆盖安装被系统跳过）
Write-Host "[2/4] 写入 MaaFwApp local.properties..." -ForegroundColor Cyan
$now = Get-Date
$buildStamp = $now.ToString("yyyyMMdd-HHmm")
$buildVersionCode = (($now.Year - 2020) * 100000000) + [int]$now.ToString("MMddHHmm")
$buildVersionName = "1.0.0-local." + $now.ToString("yyMMdd-HHmm")
$sdkEscaped = $SdkHome -replace "\\", "/"
$localProps = @(
    "sdk.dir=$sdkEscaped"
    "pi.profile=$ProfilePath"
    "build.versionCode=$buildVersionCode"
    "build.versionName=$buildVersionName"
)
if ($Abi -ne "universal") {
    $localProps += "build.debugAbi=$Abi"
    $localProps += "build.releaseAbi=$Abi"
}
Set-Content -Path (Join-Path $MaaFwAppDir "local.properties") -Value ($localProps -join "`n") -Encoding ASCII
Write-Host "[VERSION] 本次出包版本：$buildVersionName ($buildVersionCode)" -ForegroundColor DarkGray

# 4. 执行 Gradle 编译
Write-Host "[3/4] 开始编译 MaaShifty ($BuildType / $Abi)..." -ForegroundColor Cyan
Push-Location $MaaFwAppDir
try {
    $gradleTask = if ($BuildType -eq "release") { ":app:assembleRelease" } else { ":app:assembleDebug" }
    & .\gradlew.bat $gradleTask
    if ($LASTEXITCODE -ne 0) { throw "Gradle 构建失败（退出码：$LASTEXITCODE）" }
} finally {
    Pop-Location
}

# 5. 拷贝 APK 到 dist/
Write-Host "[4/4] 收集 APK 产物到 dist/..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null
$apkSearchRoot = Join-Path $MaaFwAppDir "app\build\outputs\apk\$BuildType"
$apks = Get-ChildItem -Path $apkSearchRoot -Filter "*.apk" -Recurse
if (-not $apks) {
    throw "未在 $apkSearchRoot 下找到生成的 APK 文件。"
}

$copied = @()
Get-ChildItem -Path $DistDir -Filter "MaaShifty-$BuildType-$Abi*.apk" -ErrorAction SilentlyContinue | Remove-Item -Force
foreach ($apk in $apks) {
    $destName = "MaaShifty-$BuildType-$Abi-$buildStamp.apk"
    $destPath = Join-Path $DistDir $destName
    Copy-Item -LiteralPath $apk.FullName -Destination $destPath -Force
    $sizeMB = [math]::Round((Get-Item $destPath).Length / 1MB, 2)
    Write-Host "[OK] 已生成：$destPath ($sizeMB MB)" -ForegroundColor Green
    $copied += $destPath
}

if ($Install -and $copied.Count -gt 0) {
    $adbExe = Join-Path $SdkHome "platform-tools\adb.exe"
    Write-Host "[ADB] 正在安装到已连接的安卓设备..." -ForegroundColor Cyan
    & $adbExe install -r $copied[0]
    if ($LASTEXITCODE -ne 0) { throw "adb install 失败，请检查 USB 调试连接" }
    Write-Host "[OK] 已成功安装到手机！" -ForegroundColor Green
}
