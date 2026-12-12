@echo off
rem Double-click this file (or run it from Command Prompt) to install dupefind on Windows.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set RESULT=%ERRORLEVEL%
if "%CI%"=="" pause
exit /b %RESULT%
