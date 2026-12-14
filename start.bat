@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 3dsDrop 本地控制台

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 app.py %*
    goto :done
)

where python >nul 2>nul
if %errorlevel%==0 (
    python app.py %*
    goto :done
)

echo [错误] 未找到 Python 3，请先安装 Python 3 或运行打包好的 3dsDrop.exe
pause
exit /b 1

:done
if %errorlevel% neq 0 (
    echo.
    echo 程序异常退出，错误码：%errorlevel%
    pause
)
