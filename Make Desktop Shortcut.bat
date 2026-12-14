@echo off
title IntegrityIQ - desktop shortcut
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $sc = $ws.CreateShortcut([IO.Path]::Combine($ws.SpecialFolders('Desktop'), 'IntegrityIQ.lnk')); $sc.TargetPath = [IO.Path]::Combine('%CD%', 'Launch IntegrityIQ.bat'); $sc.WorkingDirectory = '%CD%'; $sc.Description = 'IntegrityIQ - Data Quality Platform (offline)'; $ico = [IO.Path]::Combine('%CD%', 'integrityiq.ico'); if (Test-Path $ico) { $sc.IconLocation = $ico }; $sc.Save()"
echo.
echo Done - an "IntegrityIQ" shortcut is now on your Desktop.
echo Double-click it any time to open the app. No terminal needed.
echo.
pause
