@echo off
setlocal
title PhoneMic Deck PC - Cai dat tu dong
cd /d "%~dp0"

echo ============================================================
echo   PhoneMic Deck PC - Auto Setup (Stream Deck + Live ADB Mic)
echo ============================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [LOI] Khong tim thay Python 3. Hay cai Python 3.10+ truoc.
    pause
    exit /b 1
)

echo [1/4] Cai dat thu vien Python (sounddevice, pystray, Pillow, numpy)...
python -m pip install --upgrade -r "%~dp0requirements.txt"
if errorlevel 1 (
    echo [LOI] Cai thu vien Python that bai.
    pause
    exit /b 1
)

echo.
echo [2/4] Kiem tra goi am thanh Valorant & Meme...
if not exist "%~dp0sounds\valorant\val_raze.wav" (
    echo Chua thay file am thanh da tai san. Dang tai tu catalog...
    python "%~dp0scripts\download-sounds.py"
) else (
    echo Da co san bo am thanh Valorant & Meme trong thu muc sounds\.
)

echo.
echo [3/4] Kiem tra VB-Audio Virtual Cable (Micro ao)...
if not exist "%~dp0vbcable\extracted\VBCABLE_Setup_x64.exe" (
    echo Dang tai VB-Audio Virtual Cable chinh chu...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "New-Item -ItemType Directory -Force -Path '%~dp0vbcable\extracted' | Out-Null; Invoke-WebRequest -Uri 'https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip' -OutFile '%~dp0vbcable\VBCABLE_Driver_Pack46.zip' -UseBasicParsing; Expand-Archive -Path '%~dp0vbcable\VBCABLE_Driver_Pack46.zip' -DestinationPath '%~dp0vbcable\extracted' -Force"
)

powershell -NoProfile -Command "if (Get-CimInstance Win32_SoundDevice | Where-Object { $_.Name -like '*VB-Audio*' }) { exit 0 } else { exit 1 }"
if errorlevel 1 (
    echo [CHU Y] May tinh chua cai VB-Cable. Dang mo trinh cai dat driver...
    echo Hay bam Yes o hop thoai UAC, sau do bam "Install Driver".
    call "%~dp0Install-VBCable.bat"
) else (
    echo VB-Audio Virtual Cable da duoc cai dat.
)

echo.
echo [4/4] Bat tu khoi dong cung Windows va khoi chay PhoneMic Deck PC...
python "%~dp0pc-app\phonemic_pc.py" --install-autostart
call "%~dp0Start-PhoneMicPC.bat"

echo.
echo ============================================================
echo   HOAN TAT!
echo   - Bieu tuong PhoneMic Deck PC da xuat hien o System Tray.
echo   - Web Stream Deck: http://127.0.0.1:27191/
echo   - Trong Discord/Valorant/Zoom, chon Input = CABLE Output.
echo ============================================================
pause
