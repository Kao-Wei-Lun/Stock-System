@echo off
setlocal EnableExtensions
call "%~dp0scripts\start.bat" monitor
exit /b %errorlevel%
