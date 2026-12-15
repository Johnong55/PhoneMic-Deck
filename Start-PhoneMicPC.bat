@echo off
setlocal
for /f "delims=" %%P in ('where pythonw 2^>nul') do (
    start "" "%%P" "%~dp0pc-app\phonemic_pc.py"
    exit /b 0
)
start "" pythonw "%~dp0pc-app\phonemic_pc.py"
