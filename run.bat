@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    py -m streamlit run app.py
    goto :eof
)

where python >nul 2>nul
if %errorlevel%==0 (
    python -m streamlit run app.py
    goto :eof
)

echo [ERROR] Python 3.10+ was not found.
echo Install Python from https://www.python.org/downloads/ and run:
echo   py -m pip install -r requirements.txt
pause
