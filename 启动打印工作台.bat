@echo off
chcp 65001 >nul
title 批量打印工作台
cd /d "%~dp0"

set "PY="
set "CAND=%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if exist "%CAND%" set "PY=%CAND%"

if not defined PY (
  py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)

if not defined PY (
  echo.
  echo   没有找到可用的 Python 3，请先安装 Python 3.9 及以上版本。
  echo   安装后在命令行执行： pip install pywin32 pillow pypdfium2
  echo.
  pause
  exit /b 1
)

%PY% -c "import win32print, PIL, pypdfium2" >nul 2>nul
if errorlevel 1 (
  echo 首次运行，正在安装所需组件...
  %PY% -m pip install --quiet --disable-pip-version-check pywin32 pillow pypdfium2
)

echo.
echo   正在启动打印工作台，请稍候...
echo.
%PY% server.py %*

if errorlevel 1 (
  echo.
  echo   服务异常退出，上面是错误信息。
  pause
)
