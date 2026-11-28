@echo off
rem Abre PC Saves to Deck sin ventana de consola; el panel se abre en el navegador.
cd /d "%~dp0"
where pythonw >NUL 2>NUL
if %errorlevel%==0 (
  start "" pythonw pcsaves_server.py %*
) else (
  start "PC Saves to Deck" python pcsaves_server.py %*
)
