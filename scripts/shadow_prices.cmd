@echo off
rem Predix Weather shadow mode: prices as_of at decision moments (T-1 12:00, T-1 18:00, T 08:00, T 12:00 local)
setlocal
cd /d "%~dp0.."
if not exist "data\logs" mkdir "data\logs"
".venv\Scripts\predix.exe" job prices >> "data\logs\prices.log" 2>&1
