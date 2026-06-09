@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python not found on PATH. Install Python 3.10+ and re-run.
    exit /b 1
)

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install pyinstaller

python -m PyInstaller ^
    --noconfirm ^
    --onefile ^
    --windowed ^
    --name OdooAttendance ^
    --collect-submodules keyring.backends ^
    odoo_attendance.py

echo.
echo Build done. EXE at: dist\OdooAttendance.exe
endlocal
