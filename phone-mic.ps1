[CmdletBinding()]
param(
    [ValidateSet('voice', 'standard', 'raw')]
    [string]$Mode = 'voice',

    [ValidateRange(5, 500)]
    [int]$BufferMs = 30,

    [ValidateSet('raw', 'opus')]
    [string]$Codec = 'raw',

    [string]$Serial = '',

    [ValidateRange(0, 86400)]
    [int]$TimeLimit = 0,

    [switch]$OpenMixer
)

$ErrorActionPreference = 'Stop'

function Resolve-ToolPath {
    param(
        [string]$CommandName,
        [string[]]$FallbackPaths
    )

    $cmd = Get-Command $CommandName -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source)) {
        return $cmd.Source
    }

    foreach ($candidate in $FallbackPaths) {
        if ($candidate -like '*`**') {
            $found = Get-ChildItem -Path $candidate -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($found) {
                return $found.FullName
            }
        } elseif (Test-Path $candidate) {
            return $candidate
        }
    }

    return $null
}

$adbPath = Resolve-ToolPath -CommandName 'adb' -FallbackPaths @(
    "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe"
)
if (-not $adbPath) {
    Write-Host '[LOI] Khong tim thay adb.exe trong PATH hoac Android SDK.' -ForegroundColor Red
    exit 1
}

$env:ADB = $adbPath

$scrcpyPath = Resolve-ToolPath -CommandName 'scrcpy' -FallbackPaths @(
    "$env:LOCALAPPDATA\Microsoft\WinGet\Links\scrcpy.exe",
    "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Genymobile.scrcpy*\*\scrcpy.exe"
)
if (-not $scrcpyPath) {
    Write-Host '[LOI] Khong tim thay scrcpy.exe. Hay cai dat bang: winget install --exact --id Genymobile.scrcpy' -ForegroundColor Red
    exit 1
}

$adbOutput = & $adbPath devices -l 2>&1
$deviceLines = $adbOutput | Where-Object { $_ -match '^\S+\s+(device|unauthorized|offline)\b' }

if (-not $deviceLines) {
    Write-Host '[LOI] Khong phat hien dien thoai Android nao qua ADB.' -ForegroundColor Red
    Write-Host 'Hay cam cap USB (hoac ket noi ADB) va bat USB Debugging tren dien thoai.' -ForegroundColor Yellow
    exit 1
}

$readyDevices = @()
foreach ($line in $deviceLines) {
    if ($line -match '^(\S+)\s+(\S+)(.*)$') {
        $devSerial = $Matches[1]
        $devState = $Matches[2]
        $devExtra = $Matches[3].Trim()
        if ($devState -eq 'device') {
            $modelName = $devSerial
            if ($devExtra -match 'model:(\S+)') {
                $modelName = $Matches[1]
            }
            $readyDevices += [PSCustomObject]@{
                Serial = $devSerial
                Model  = $modelName
            }
        } else {
            Write-Host "[CANH BAO] Thiet bi $devSerial dang o trang thai '$devState'." -ForegroundColor Yellow
        }
    }
}

if ($readyDevices.Count -eq 0) {
    Write-Host '[LOI] Chua co thiet bi ADB nao o trang thai san sang (device). Neu thay thong bao tren dien thoai, hay bam Allow USB debugging.' -ForegroundColor Red
    exit 1
}

if ($Serial) {
    $selected = $readyDevices | Where-Object { $_.Serial -eq $Serial } | Select-Object -First 1
    if (-not $selected) {
        Write-Host "[LOI] Khong tim thay thiet bi co serial '$Serial' o trang thai device." -ForegroundColor Red
        exit 1
    }
} else {
    $selected = $readyDevices[0]
}

$sourceMap = @{
    'voice'    = 'mic-voice-communication'
    'standard' = 'mic'
    'raw'      = 'mic-unprocessed'
}
$audioSource = $sourceMap[$Mode]

$vbCable = Get-CimInstance Win32_SoundDevice -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -like '*VB-Audio*' }

Write-Host '============================================================' -ForegroundColor Cyan
Write-Host " Thiet bi Android : $($selected.Model) ($($selected.Serial))" -ForegroundColor Green
Write-Host " Che do mic       : $Mode ($audioSource)"
Write-Host " Codec / Buffer   : $Codec / ${BufferMs} ms"
if ($vbCable) {
    Write-Host ' VB-Audio Cable   : DA CAI DAT' -ForegroundColor Green
    Write-Host ' - Trong Volume Mixer (Open-AudioRouting.bat): chon Output cho scrcpy = CABLE Input (VB-Audio Virtual Cable)' -ForegroundColor Gray
    Write-Host ' - Trong Discord/Zoom/Meet/OBS: chon Microphone = CABLE Output (VB-Audio Virtual Cable)' -ForegroundColor Gray
} else {
    Write-Host ' VB-Audio Cable   : CHUA CAI DAT' -ForegroundColor Yellow
    Write-Host ' - Am thanh mic se phat ra loa laptop de kiem tra.' -ForegroundColor Yellow
    Write-Host ' - De bien thanh Micro ao cho Zoom/Discord/Meet, hay chay Install-VBCable.bat truoc.' -ForegroundColor Yellow
}
Write-Host ' Nhan Ctrl+C trong cua so nay de dung mic.' -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan

if ($OpenMixer) {
    Start-Process 'ms-settings:apps-volume'
}

$scrcpyArgs = @(
    '-s', $selected.Serial,
    '--no-video',
    '--no-control',
    '--require-audio',
    "--audio-source=$audioSource",
    "--audio-codec=$Codec",
    "--audio-buffer=$BufferMs"
)

if ($TimeLimit -gt 0) {
    $scrcpyArgs += "--time-limit=$TimeLimit"
}

& $scrcpyPath @scrcpyArgs
$exitCode = $LASTEXITCODE
exit $exitCode
