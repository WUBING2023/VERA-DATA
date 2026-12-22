@echo off
setlocal DisableDelayedExpansion
"%~dp0runtime\python.exe" -I -B -X utf8 -m vera_data %*
exit /b %errorlevel%
