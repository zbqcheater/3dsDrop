@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 3dsDrop 启动器

rem 桌面模式优先使用 pythonw 启动，不残留黑色命令行窗口；--web 模式使用控制台便于查看地址
echo %* | findstr /i /c:"--web" >nul
if %errorlevel%==0 goto :console_mode

where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw app.py %*
    exit /b 0
)

where py >nul 2>nul
if %errorlevel%==0 (
    for /f "delims=" %%i in ('py -3 -c "import sys, pathlib; print(pathlib.Path(sys.executable).with_name('pythonw.exe'))"') do (
        if exist "%%i" (
            start "" "%%i" app.py %*
            exit /b 0
        )
    )
)

:console_mode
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
