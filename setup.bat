@echo off
REM ============================================================
REM  ARMGUARD RDS V1 - one-time local setup (Windows)
REM  Run this ONCE. Afterwards, use runserver.bat to start.
REM ============================================================
setlocal
cd /d "%~dp0"

echo.
echo === [1/6] Checking Python ===
python --version
if errorlevel 1 (
    echo.
    echo ERROR: Python is not installed or not on PATH.
    echo Install Python 3.12+ from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" during install.
    pause
    exit /b 1
)

echo.
echo === [2/6] Creating virtual environment (venv) ===
if exist "venv\Scripts\python.exe" (
    echo venv already exists - skipping.
) else (
    python -m venv venv
)

echo.
echo === [3/6] Installing dependencies ===
call "venv\Scripts\activate.bat"
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install django-filter

echo.
echo === [4/6] Creating .env file ===
if exist ".env" (
    echo .env already exists - leaving it untouched.
) else (
    copy ".env.example" ".env" >nul
    REM Generate a real Django secret key and write it into .env
    for /f "delims=" %%K in ('python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"') do set "SECRETKEY=%%K"
    REM Replace the placeholder secret key line and enable DEBUG for local use
    python -c "import re,io; p='.env'; s=io.open(p,encoding='utf-8').read(); s=re.sub(r'DJANGO_SECRET_KEY=.*', 'DJANGO_SECRET_KEY=%SECRETKEY%', s); s=re.sub(r'DJANGO_DEBUG=.*', 'DJANGO_DEBUG=True', s); io.open(p,'w',encoding='utf-8').write(s)"
    echo .env created with a fresh secret key and DEBUG=True.
)

echo.
echo === [5/6] Applying database migrations ===
cd project
REM Merge any conflicting migration leaf nodes first (repo ships with two
REM unmerged branches in the inventory app). --no-input auto-accepts the merge.
python manage.py makemigrations --merge --no-input
python manage.py migrate
cd ..

echo.
echo === [6/6] Create your admin (superuser) login ===
echo You will be asked for a username, email, and password.
cd project
python manage.py createsuperuser
cd ..

echo.
echo ============================================================
echo  SETUP COMPLETE.
echo  Start the server anytime by running:  runserver.bat
echo  Then open:  http://127.0.0.1:8000/
echo ============================================================
pause
endlocal
