@echo off
chcp 65001 > nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo 準備がまだです。README.md の「準備」を実行してください。
  pause
  exit /b 1
)
.venv\Scripts\python -m kakeibo
pause
