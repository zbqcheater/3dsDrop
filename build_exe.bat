@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 打包 3dsDrop（Windows 目录版）

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    set "PY=python"
)

rem 使用目录版（onedir）：运行时无需向系统临时目录解压 DLL，启动更快、更不易被杀毒软件误报
set "PYINSTALLER_CONFIG_DIR=%~dp0.uv-cache\pyinstaller"

echo 正在检查 PyInstaller…
%PY% -m PyInstaller --version >nul 2>nul
if %errorlevel% neq 0 (
    echo 正在安装 PyInstaller…
    %PY% -m pip install -U pyinstaller
    if %errorlevel% neq 0 goto :fail
)

echo 正在打包…
%PY% -m PyInstaller --noconfirm --clean --onedir --noconsole --name 3dsDrop ^
    --hidden-import tkinter --hidden-import tkinter.ttk ^
    --hidden-import tkinter.filedialog --hidden-import tkinter.simpledialog ^
    --add-data "dsdrop/web/static;dsdrop/web/static" ^
    app.py
if %errorlevel% neq 0 goto :fail

rem 若构建环境处于低完整性（如某些沙箱），重置产物完整性标签，避免双击运行时被系统强制降为低权限而无法写入用户目录
icacls "%~dp0dist\3dsDrop" /setintegritylevel Medium /T /C >nul 2>nul

echo.
echo 打包完成：dist\3dsDrop\3dsDrop.exe
echo 复制到其他电脑时，请整个复制 dist\3dsDrop 文件夹。
pause
exit /b 0

:fail
echo.
echo 打包失败，请查看上方错误信息。
pause
exit /b 1
