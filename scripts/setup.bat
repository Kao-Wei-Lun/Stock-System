@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0.."
set "PROJECT_ROOT=%CD%"
set "FUBON_NEO_VERSION=2.5.0"
set "FUBON_NEO_WHEEL=%PROJECT_ROOT%\docs\fubon_neo-%FUBON_NEO_VERSION%-cp37-abi3-win_amd64.whl"
set "FUBON_NEO_PACKAGE=fubon-neo==%FUBON_NEO_VERSION%"
if exist "%FUBON_NEO_WHEEL%" set "FUBON_NEO_PACKAGE=%FUBON_NEO_WHEEL%"

python --version >nul 2>&1 || (echo [ERROR] Python 3.10+ is required. & exit /b 1)
where npm >nul 2>&1 || (echo [ERROR] Node.js 18+ is required. & exit /b 1)

if not exist "%PROJECT_ROOT%\venv\Scripts\python.exe" python -m venv "%PROJECT_ROOT%\venv"
if errorlevel 1 exit /b 1
"%PROJECT_ROOT%\venv\Scripts\python.exe" -m pip install -r "%PROJECT_ROOT%\backend\requirements.txt"
if errorlevel 1 exit /b 1
"%PROJECT_ROOT%\venv\Scripts\python.exe" -m pip --isolated install --index-url https://pypi.org/simple --only-binary=:all: "%FUBON_NEO_PACKAGE%" "fugle-marketdata==2.8.0"
if errorlevel 1 exit /b 1
cd /d "%PROJECT_ROOT%\frontend"
call npm install
if errorlevel 1 exit /b 1
call "%PROJECT_ROOT%\scripts\build-frontend.bat"
