$ErrorActionPreference = 'Stop'

$appDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$sdkRoot = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } else { "$env:LOCALAPPDATA\Android\Sdk" }
$buildTools = Join-Path $sdkRoot 'build-tools\35.0.1'
$platformJar = Join-Path $sdkRoot 'platforms\android-35\android.jar'
$debugKeystore = Join-Path $env:USERPROFILE '.android\debug.keystore'

$aapt2 = Join-Path $buildTools 'aapt2.exe'
$d8 = Join-Path $buildTools 'd8.bat'
$zipalign = Join-Path $buildTools 'zipalign.exe'
$apksigner = Join-Path $buildTools 'apksigner.bat'

foreach ($req in @($aapt2, $d8, $zipalign, $apksigner, $platformJar, $debugKeystore)) {
    if (-not (Test-Path $req)) {
        throw "Missing required build file: $req"
    }
}

$buildDir = Join-Path $appDir 'build'
$resCompiled = Join-Path $buildDir 'res_compiled'
$genDir = Join-Path $buildDir 'gen'
$objDir = Join-Path $buildDir 'obj'
$dexDir = Join-Path $buildDir 'dex'

if (Test-Path $buildDir) {
    Remove-Item -Recurse -Force $buildDir
}
New-Item -ItemType Directory -Force -Path $resCompiled, $genDir, $objDir, $dexDir | Out-Null

Write-Host '[1/6] Compiling Android resources...' -ForegroundColor Cyan
& $aapt2 compile --dir (Join-Path $appDir 'res') -o (Join-Path $resCompiled 'resources.zip')
if ($LASTEXITCODE -ne 0) { throw 'aapt2 compile failed' }

$resApk = Join-Path $buildDir 'res.apk'
& $aapt2 link `
    -o $resApk `
    -I $platformJar `
    --manifest (Join-Path $appDir 'AndroidManifest.xml') `
    --java $genDir `
    --min-sdk-version 29 `
    --target-sdk-version 35 `
    (Join-Path $resCompiled 'resources.zip')
if ($LASTEXITCODE -ne 0) { throw 'aapt2 link failed' }

Write-Host '[2/6] Compiling Java sources...' -ForegroundColor Cyan
$javaFiles = @(
    Get-ChildItem -Path $genDir -Recurse -Filter '*.java' | ForEach-Object { $_.FullName }
    Get-ChildItem -Path (Join-Path $appDir 'src') -Recurse -Filter '*.java' | ForEach-Object { $_.FullName }
)
& javac --release 11 -encoding UTF-8 -classpath $platformJar -d $objDir @javaFiles
if ($LASTEXITCODE -ne 0) { throw 'javac failed' }

Write-Host '[3/6] Dexing bytecode with d8...' -ForegroundColor Cyan
$classFiles = Get-ChildItem -Path $objDir -Recurse -Filter '*.class' | ForEach-Object { $_.FullName }
& $d8 --min-api 29 --lib $platformJar --output $dexDir @classFiles
if ($LASTEXITCODE -ne 0) { throw 'd8 failed' }

Write-Host '[4/6] Packaging and aligning APK...' -ForegroundColor Cyan
$unalignedApk = Join-Path $buildDir 'unaligned.apk'
$alignedApk = Join-Path $buildDir 'aligned.apk'
$finalApk = Join-Path $buildDir 'PhoneMic.apk'

$pyMerge = @"
import zipfile
with zipfile.ZipFile(r'$resApk', 'r') as zin, zipfile.ZipFile(r'$unalignedApk', 'w') as zout:
    for item in zin.infolist():
        data = zin.read(item.filename)
        ctype = zipfile.ZIP_STORED if item.filename == 'resources.arsc' else item.compress_type
        zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
        zi.compress_type = ctype
        zout.writestr(zi, data, compress_type=ctype)
    zout.write(r'$(Join-Path $dexDir "classes.dex")', 'classes.dex', compress_type=zipfile.ZIP_DEFLATED)
"@
python -c $pyMerge
if ($LASTEXITCODE -ne 0) { throw 'APK merge failed' }

& $zipalign -p -f 4 $unalignedApk $alignedApk
if ($LASTEXITCODE -ne 0) { throw 'zipalign failed' }

Write-Host '[5/6] Signing and verifying APK...' -ForegroundColor Cyan
& $apksigner sign `
    --ks $debugKeystore `
    --ks-key-alias androiddebugkey `
    --ks-pass pass:android `
    --key-pass pass:android `
    --out $finalApk `
    $alignedApk
if ($LASTEXITCODE -ne 0) { throw 'apksigner sign failed' }

& $apksigner verify $finalApk
if ($LASTEXITCODE -ne 0) { throw 'apksigner verify failed' }

Write-Host '[6/6] Installing on connected ADB device and granting permissions...' -ForegroundColor Cyan
$adb = (Get-Command adb -ErrorAction SilentlyContinue).Source
if (-not $adb) { $adb = Join-Path $sdkRoot 'platform-tools\adb.exe' }

& $adb install -r $finalApk
if ($LASTEXITCODE -ne 0) { throw 'adb install failed' }

& $adb shell pm grant com.phonemic.live android.permission.RECORD_AUDIO
& $adb shell pm grant com.phonemic.live android.permission.POST_NOTIFICATIONS

Write-Host "Build and install complete: $finalApk" -ForegroundColor Green
