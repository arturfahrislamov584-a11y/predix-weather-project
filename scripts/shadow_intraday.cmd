@echo off
rem Predix Weather shadow mode: intraday (BBO every 5 min, full book every 30 min, trades, observations)
setlocal
cd /d "%~dp0.."
if not exist "data\logs" mkdir "data\logs"
".venv\Scripts\predix.exe" job intraday >> "data\logs\intraday.log" 2>&1
