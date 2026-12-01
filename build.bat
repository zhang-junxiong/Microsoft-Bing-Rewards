@echo off
setlocal
chcp 65001 >nul
if not defined PYTHON set "PYTHON=python"
"%PYTHON%" "%~dp0tools\build_release.py" %*
exit /b %errorlevel%
