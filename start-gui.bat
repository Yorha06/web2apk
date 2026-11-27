@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem Prefer the Python launcher, but verify it has an interpreter installed.
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 goto run_py
)
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 goto run_python
)

echo [SETUP] Python was not found. Trying to install Python 3.12 with winget.
where winget >nul 2>nul
if errorlevel 1 (
  echo ERROR: winget is not available. Install Python 3.12 from python.org and run this again.
  pause
  exit /b 1
)
winget install --id Python.Python.3.12 --exact --scope user --silent --accept-package-agreements --accept-source-agreements
if errorlevel 1 winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
set "PATH=%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts;%PATH%"
where py >nul 2>nul
if not errorlevel 1 (
  py -3.12 -c "import sys" >nul 2>nul
  if not errorlevel 1 goto run_py
)
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 goto run_python
)
echo ERROR: Python was not detected after installation. Restart Windows and try again.
pause
exit /b 1

:run_py
py -3 gui.py
goto report
:run_python
python gui.py
:report
if errorlevel 1 (
  echo.
  echo The GUI stopped with an error. Check the messages above.
  pause
)
