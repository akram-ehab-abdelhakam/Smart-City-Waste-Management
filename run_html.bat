@echo off
REM Smart City Waste Management - original HTML UI on the live Mesa backend
cd /d "%~dp0"
python -m pip install --quiet "mesa>=2.4,<3"
echo Starting backend at http://127.0.0.1:8000  (Ctrl+C to stop)
python server.py
pause
