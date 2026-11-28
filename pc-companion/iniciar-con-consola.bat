@echo off
rem Igual que iniciar.bat pero mostrando el registro en una consola.
cd /d "%~dp0"
python pcsaves_server.py %*
pause
