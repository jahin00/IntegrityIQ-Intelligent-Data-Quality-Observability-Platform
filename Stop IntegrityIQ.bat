@echo off
title Stop IntegrityIQ
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }"
echo.
echo IntegrityIQ engine stopped. You can close the app window too.
echo.
timeout /t 4 >nul
