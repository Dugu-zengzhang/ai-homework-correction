@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 优先使用项目已验证的 Python 3.13；不存在则回退到 PATH 里的 python
set "PY=python"
if exist "E:\Software for Function\Python\python.exe" set "PY=E:\Software for Function\Python\python.exe"
if "%AI_HOMEWORK_PORT%"=="" set "AI_HOMEWORK_PORT=5000"

if "%PY%"=="python" (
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
)

if /i "%~1"=="start" goto start
if /i "%~1"=="restart" goto restart
if /i "%~1"=="stop" goto stop

:menu
echo.
echo ========================================
echo   AI 智能作业批改平台 启动器
echo   Python: %PY%
echo   端口:   %AI_HOMEWORK_PORT%
echo ----------------------------------------
echo   1. 启动服务
echo   2. 重启服务（先结束旧服务再启动）
echo   3. 停止服务
echo   4. 退出
echo ========================================
set "choice="
set /p "choice=请输入选项 [1/2/3/4]："
if "%choice%"=="1" goto start
if "%choice%"=="2" goto restart
if "%choice%"=="3" goto stop
if "%choice%"=="4" exit /b 0
goto menu

:start
echo 正在启动 AI 智能作业批改平台...
"%PY%" run.py
echo 服务已结束。
if not "%~1"=="" exit /b 0
goto menu

:restart
call :kill_port
echo 正在启动 AI 智能作业批改平台...
"%PY%" run.py
echo 服务已结束。
if not "%~1"=="" exit /b 0
goto menu

:stop
call :kill_port
echo 服务已停止。
if not "%~1"=="" exit /b 0
goto menu

:kill_port
powershell -NoProfile -Command "$p=[int]$env:AI_HOMEWORK_PORT; Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ('正在结束端口 '+$p+' 上的进程 PID='+$_.OwningProcess); Stop-Process -Id $_.OwningProcess -Force }"
goto :eof
