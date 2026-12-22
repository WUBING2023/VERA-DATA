@echo off
setlocal DisableDelayedExpansion
"%~dp0runtime\python.exe" -I -B -X utf8 -m nexus.studio %*
set "nexus_code=%errorlevel%"
if not "%nexus_code%"=="0" if "%~1"=="" pause
exit /b %nexus_code%
