@echo off
setlocal
for %%I in ("%~dp0..") do set "ROOT=%%~fI\"
pushd "%ROOT%"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
  echo Local .venv not found: "%PYTHON%" 1>&2
  popd
  exit /b 2
)
"%PYTHON%" -m PyInstaller --noconfirm --clean "%ROOT%PNSMapScanner.spec"
set "BUILD_EXIT=%ERRORLEVEL%"
popd
endlocal & exit /b %BUILD_EXIT%
