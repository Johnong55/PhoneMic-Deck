@echo off
setlocal
set "SETUP_EXE=%~dp0vbcable\extracted\VBCABLE_Setup_x64.exe"
if not exist "%SETUP_EXE%" (
    echo [Loi] Khong tim thay file cai dat: "%SETUP_EXE%"
    pause
    exit /b 1
)
echo Dang mo trinh cai dat VB-Audio Virtual Cable voi quyen Administrator...
echo Hay bam "Yes" o hop thoai UAC, sau do bam "Install Driver".
powershell -NoProfile -Command "Start-Process -FilePath '%SETUP_EXE%' -Verb RunAs"
