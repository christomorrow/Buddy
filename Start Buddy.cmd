@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Run-Buddy.ps1"
if errorlevel 1 pause
