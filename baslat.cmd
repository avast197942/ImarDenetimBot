@echo off
REM ImarDenetimBot - yalnizca 127.0.0.1:8000, tek worker. Arka planda gizli pencerede baslatir.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if ($c) { Write-Host 'Sunucu zaten calisiyor.' } else { Start-Process -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000','--workers','1' -WorkingDirectory '%~dp0' -WindowStyle Hidden }"
timeout /t 5 /nobreak >nul
start "" http://127.0.0.1:8000
