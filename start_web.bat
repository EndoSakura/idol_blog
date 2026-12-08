@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 坂道博客抓图助手 - Web 控制台
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "PY_EXE="
set "PY_ARGS="
for /f "delims=" %%I in ('where python.exe 2^>nul') do (
    echo "%%I" | findstr /i "WindowsApps" >nul
    if errorlevel 1 (
        if not defined PY_EXE set "PY_EXE=%%I"
    )
)
if not defined PY_EXE (
    where py.exe >nul 2>&1
    if not errorlevel 1 (
        set "PY_EXE=py.exe"
        set "PY_ARGS=-3"
    )
)
if not defined PY_EXE (
    echo [错误] 未找到可用的 Python 环境，请先安装 Python 3 并勾选 Add Python to PATH。
    echo.
    pause
    exit /b 1
)

set "IS_RESTART=0"
set "PASS_ARGS="
:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="restart" (
    set "IS_RESTART=1"
    shift
    goto parse_args
)
if /i "%~1"=="/restart" (
    set "IS_RESTART=1"
    shift
    goto parse_args
)
if /i "%~1"=="--restart" (
    set "IS_RESTART=1"
    shift
    goto parse_args
)
set "PASS_ARGS=%PASS_ARGS% %1"
shift
goto parse_args
:args_done

if "%IS_RESTART%"=="1" (
    echo 正在重启坂道博客抓图助手（PC + iOS 局域网通用）...
) else (
    echo 正在启动坂道博客抓图助手（PC + iOS 局域网通用）...
)
"%PY_EXE%" %PY_ARGS% "%~dp0blog_tool.py" web --open --replace %PASS_ARGS%
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [提示] 服务异常退出（退出码 %EXIT_CODE%），请查看上方提示信息。
)
echo.
pause
exit /b %EXIT_CODE%
