@echo off
rem Predix Weather shadow mode: daily maintenance for all stations (contracts, yesterday actuals, eve forecasts)
setlocal
cd /d "%~dp0.."
if not exist "data\logs" mkdir "data\logs"
".venv\Scripts\predix.exe" job daily-cities >> "data\logs\daily_cities.log" 2>&1
