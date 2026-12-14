@echo off
setlocal
set "ROOT=%~dp0"
pushd "%ROOT%"
set "PYTHONPATH=%ROOT%"
set "SCANNER_HOME=%ROOT%"
if not defined SCANNER_PYTHON set "SCANNER_PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%SCANNER_PYTHON%" (
  echo Set SCANNER_PYTHON to an existing Python with PySide6, or install a local .venv. 1>&2
  echo Python not found: "%SCANNER_PYTHON%" 1>&2
  popd
  exit /b 2
)
if "%~1"=="" if not defined SCANNER_CONSOLE (
  for %%I in ("%SCANNER_PYTHON%") do set "SCANNER_PYTHONW=%%~dpIpythonw.exe"
  if exist "%SCANNER_PYTHONW%" (
    start "" "%SCANNER_PYTHONW%" -B -m pns_map_scanner
    popd
    endlocal & exit /b 0
  )
)
"%SCANNER_PYTHON%" -B -m pns_map_scanner %*
set "SCANNER_EXIT=%ERRORLEVEL%"
popd
endlocal & exit /b %SCANNER_EXIT%
