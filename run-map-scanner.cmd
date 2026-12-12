@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%"
if not defined SCANNER_PYTHON set "SCANNER_PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%SCANNER_PYTHON%" (
  echo Set SCANNER_PYTHON to an existing Python with PySide6, or install a local .venv. 1>&2
  echo Python not found: "%SCANNER_PYTHON%" 1>&2
  exit /b 2
)
"%SCANNER_PYTHON%" -B -m pns_map_scanner %*
set "SCANNER_EXIT=%ERRORLEVEL%"
endlocal & exit /b %SCANNER_EXIT%
