@echo off
chcp 65001 >nul
title 小智点歌台
cd /d "%~dp0"

set "PY=python"
where python >nul 2>nul
if errorlevel 1 (
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  ) else (
    echo 没有找到 Python，请先安装 Python 3。
    pause
    exit /b 1
  )
)

echo 正在启动小智点歌台，浏览器会自动打开...
"%PY%" app.py
echo.
echo 程序已退出。
pause
