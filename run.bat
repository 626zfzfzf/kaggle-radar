@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY=python"
where python >nul 2>nul || set "PY=py"

echo 正在启动 Kaggle Radar...
%PY% -m radar %*
if errorlevel 1 pause
