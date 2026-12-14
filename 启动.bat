@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo [错误] 未检测到 Python，请先安装 Python 3.8 或更高版本
  echo 下载地址: https://www.python.org/downloads/
  echo 安装时请勾选 "Add Python to PATH"
  echo.
  pause
  exit /b 1
)

echo 正在启动 AI 智能作业批改平台...
python run.py
pause
