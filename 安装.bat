@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"
title AI 智能作业批改平台 - 环境安装

echo ==========================================================
echo   AI 智能作业批改平台 - 一键环境安装
echo   项目目录：
cd
echo ==========================================================
echo.

rem ---------- 1. 定位 Python ----------
set "PY="
if exist "E:\Software for Function\Python\python.exe" set PY="E:\Software for Function\Python\python.exe"
if not defined PY (
    where python >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    where py >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY goto :no_python

echo [步骤 1/4] 检查 Python 版本...
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if errorlevel 1 goto :bad_python
%PY% --version

echo.
echo [步骤 2/4] 检查 pip...
%PY% -m pip --version >nul 2>nul
if errorlevel 1 (
    echo [提示] 未检测到 pip，正在尝试自动初始化...
    %PY% -m ensurepip --upgrade >nul 2>nul
)
%PY% -m pip --version >nul 2>nul
if errorlevel 1 goto :no_pip

rem ---------- 2. 安装核心依赖 ----------
echo.
echo [步骤 3/4] 安装核心运行依赖...
if not exist "requirements.txt" (
    echo [错误] 找不到 requirements.txt，请在解压后的项目根目录运行本脚本。
    goto :fail
)
call :install_pkg requirements.txt "核心"
if errorlevel 1 goto :core_fail

rem ---------- 3. 安装 OCR 依赖 ----------
echo.
echo [步骤 4/4] 安装 OCR 识别依赖...
set "OCR_OK=1"
if not exist "requirements-ocr.txt" (
    echo [警告] 未找到 requirements-ocr.txt，跳过 OCR 依赖安装。
    set "OCR_OK=0"
    goto :verify
)
call :install_pkg requirements-ocr.txt "OCR"
if errorlevel 1 (
    set "OCR_OK=0"
    echo.
    echo [警告] OCR 依赖安装失败，可能影响图片自动识别。
    echo         AI 批改主链路仍可使用，你可以在文本框中手动录入题目。
    echo         请检查网络后重新运行本脚本，或稍后在「模型设置」中使用已有环境。
)

:verify
echo.
echo [校验] 正在校验已安装依赖...
%PY% -c "import flask, requests, jwt, pypdf" >nul 2>nul
if errorlevel 1 (
    echo [错误] 核心依赖导入校验失败，请查看上方 pip 报错信息后重试。
    goto :fail
)
if "%OCR_OK%"=="1" (
    %PY% -c "import rapidocr, cv2, PIL, pytesseract, pypdfium2" >nul 2>nul
    if errorlevel 1 (
        set "OCR_OK=0"
        echo [警告] 部分 OCR 依赖导入校验失败，请重新运行本脚本。
    )
)

:summary
echo.
echo ==========================================================
echo   环境安装完成！
echo ----------------------------------------------------------
echo   接下来只需要 3 步：
echo     1. 双击 启动.bat，输入 1 启动服务
echo     2. 浏览器打开 http://127.0.0.1:5000
echo     3. 管理员登录后，在 知识库管理 - 模型设置 填写 DeepSeek API Key
echo.
if "%OCR_OK%"=="1" goto :show_ocr_ok
echo   [提示] 当前为部分完成：OCR 依赖未装好，但 AI 批改主链路可用，稍后可重跑本脚本。
goto :show_end
:show_ocr_ok
echo   [提示] 首次 OCR 会自动下载高精度模型，请保持联网并稍候。
:show_end
echo ==========================================================
echo.
pause
exit /b 0

rem ========== 子程序：安装单个 requirements 文件 ==========
:install_pkg
set "REQ_FILE=%~1"
set "PKG_NAME=%~2"
echo [安装] %PKG_NAME%：%REQ_FILE%
echo [安装] 优先使用国内镜像源...
%PY% -m pip install -r "%REQ_FILE%" -i https://pypi.tuna.tsinghua.edu.cn/simple
if not errorlevel 1 exit /b 0
echo [提示] 镜像源安装失败，正在尝试官方源...
%PY% -m pip install -r "%REQ_FILE%"
if not errorlevel 1 exit /b 0
echo [提示] 当前权限安装失败，正在尝试 --user 模式...
%PY% -m pip install -r "%REQ_FILE%" --user
if not errorlevel 1 exit /b 0
exit /b 1

rem ========== 错误处理 ==========
:no_python
echo.
echo [错误] 未检测到 Python 3.8 及以上版本。
echo 请先安装 Python，安装时务必勾选 "Add Python to PATH"：
echo   https://www.python.org/downloads/
echo 安装完成后重新双击本脚本即可。
echo.
start "" "https://www.python.org/downloads/" >nul 2>nul
pause
exit /b 1

:bad_python
echo.
echo [错误] 当前 Python 版本过低，平台需要 Python 3.8 及以上版本。
echo 请到 https://www.python.org/downloads/ 安装较新版本后重新双击本脚本。
echo.
start "" "https://www.python.org/downloads/" >nul 2>nul
pause
exit /b 1

:no_pip
echo.
echo [错误] 当前 Python 环境中 pip 不可用。
echo 可尝试在命令行执行以下命令修复：
echo   %PY% -m ensurepip --upgrade
echo 或重新安装 Python 并勾选 "Add Python to PATH"。
echo.
pause
exit /b 1

:core_fail
echo.
echo [错误] 核心依赖安装失败，可能是网络问题或权限不足。
echo 你可以尝试在项目目录手动执行：
echo   %PY% -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
echo 若使用公司/学校网络，请检查代理或切换网络后重试。
echo.
pause
exit /b 1

:fail
echo.
echo 环境安装未完成，请根据上方提示处理后重新双击本脚本。
echo.
pause
exit /b 1
