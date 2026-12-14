@echo off
echo Installing what the gold scanner needs...
python -m pip install --upgrade MetaTrader5 requests matplotlib
echo.
echo Done. Now fill in config.txt, then double-click start.bat
pause
