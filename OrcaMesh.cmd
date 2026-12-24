@echo off
setlocal
cd /d "%~dp0"
python -B "%~dp0mesh.py" --interactive
set "rc=%errorlevel%"
if not "%rc%"=="0" echo Mesh incomplete. Check the message above.
pause
exit /b %rc%
