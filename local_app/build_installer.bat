@echo off
REM ============================================================
REM  Builds the ARMGUARD Local installer (full ARMGUARD app, offline-capable).
REM    1. ArmGuardLocal\  (PyInstaller folder build - no Python needed on target PCs)
REM    2. ARMGUARD_Local_Setup_2.0.0.exe  (Inno Setup)
REM ============================================================
setlocal
cd /d "%~dp0"
set PROJ=%~dp0..\project

echo.
echo === [1/4] Finding Python ===
set PY=
where python >nul 2>nul && set PY=python
if not defined PY ( where py >nul 2>nul && set PY=py -3 )
if not defined PY if exist "%~dp0..\venv\Scripts\python.exe" set PY="%~dp0..\venv\Scripts\python.exe"
if not defined PY for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%D\python.exe" set PY="%%D\python.exe"
if not defined PY ( echo Python 3.10+ was not found. Install it from https://www.python.org/downloads/ & pause & exit /b 1 )
echo Using: %PY%

echo.
echo === [2/4] Preparing build environment (build_env - separate from the project venv) ===
if not exist build_env\Scripts\python.exe %PY% -m venv build_env
if not exist build_env\Scripts\python.exe ( echo Could not create build_env. & pause & exit /b 1 )
call build_env\Scripts\activate.bat
python -m pip install --upgrade pip >nul
python -m pip install -r "%~dp0..\requirements.txt" || ( echo Could not install ARMGUARD requirements. & pause & exit /b 1 )
python -m pip install "pyinstaller>=6.16" waitress pillow || ( echo Could not install build tools. & pause & exit /b 1 )

echo.
echo === [3/4] Building ArmGuardLocal ===
if not exist armguard.ico python make_icon.py
REM PyInstaller's Django hook loads the settings to find every app/URL module.
set DJANGO_SETTINGS_MODULE=armguard.settings.local
set PYTHONPATH=%PROJ%
if exist ArmGuardLocal.spec del ArmGuardLocal.spec
pyinstaller --noconfirm --clean --windowed --name ArmGuardLocal --icon armguard.ico ^
  --paths "%PROJ%" ^
  --add-data "%PROJ%\armguard;armguard" ^
  --add-data "%PROJ%\utils;utils" ^
  --add-data "%PROJ%\card_templates;card_templates" ^
  --collect-all django --collect-all rest_framework --collect-all drf_spectacular ^
  --collect-all django_otp --collect-all django_filters --collect-all whitenoise ^
  --collect-all fitz --collect-all pymupdf --collect-all qrcode --collect-all openpyxl ^
  --collect-submodules armguard --collect-submodules utils ^
  --hidden-import waitress ^
  "%PROJ%\armguard_local_server.py" || ( echo Build failed. & pause & exit /b 1 )

for /f "delims=" %%H in ('powershell -NoProfile -Command "(Get-FileHash dist\ArmGuardLocal\ArmGuardLocal.exe -Algorithm SHA256).Hash.ToLower()"') do set APPHASH=%%H
> dist\APP_HASH.txt echo %APPHASH%
echo.
echo   App hash of this build: %APPHASH%
echo   (saved to dist\APP_HASH.txt - add it in Django Admin ^> Local App clients ^> Approved app hashes)

echo.
echo === [4/4] Building the installer ===
set ISCC=
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 7\ISCC.exe" set ISCC="%ProgramFiles%\Inno Setup 7\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe" set ISCC="%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe" set ISCC="%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set ISCC="%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set ISCC="%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC (
  echo   Inno Setup is not installed - only the folder dist\ArmGuardLocal\ was built.
  goto done
)
%ISCC% installer.iss || ( echo Installer build failed. & pause & exit /b 1 )
echo   Installer: dist\ARMGUARD_Local_Setup_2.0.0.exe

:done
echo.
echo Done.
pause
