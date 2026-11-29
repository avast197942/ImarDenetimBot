@echo off
REM Yalnizca bu klasordeki .venv python ile calisan sunucuyu durdurur.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$v = (Resolve-Path '.venv').Path; Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; if ($p -and $p.Path -like ($v + '*')) { Stop-Process -Id $p.Id -Force; Write-Host 'Durduruldu.' } else { Write-Host 'Port 8000 baska bir programda; dokunulmadi.' } }"
