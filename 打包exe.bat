@echo off
chcp 65001 >nul
title 打包 exe
cd /d "%~dp0"

set "PY=%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\pyinstaller.exe"
if not exist "%PY%" (
  echo 找不到 pyinstaller，先装一下：
  echo   pip install pyinstaller
  pause
  exit /b 1
)

echo 正在生成图标...
"%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe" tools\make_icon.py

echo 正在打包，大约 1 分钟...
rem 旧 exe 先改名，避免打包时删不掉（比如 exe 还开着、或被同步盘占用）
if exist "dist\批量打印工作台.exe" (
  if exist "dist\批量打印工作台.old.exe" del /f /q "dist\批量打印工作台.old.exe" >nul 2>&1
  ren "dist\批量打印工作台.exe" "批量打印工作台.old.exe" >nul 2>&1
)
"%PY%" --noconfirm --clean --onefile --noconsole ^
  --name "批量打印工作台" ^
  --icon app.ico ^
  --add-data "web;web" ^
  --hidden-import py7zr --hidden-import pybcj --hidden-import pyppmd ^
  --hidden-import pyzstd --hidden-import inflate64 --hidden-import multivolumefile ^
  --collect-binaries pypdfium2 ^
  server.py

if errorlevel 1 (
  echo.
  echo 打包失败，看上面的报错。
  pause
  exit /b 1
)

if exist "dist\批量打印工作台.old.exe" del /f /q "dist\批量打印工作台.old.exe" >nul 2>&1

echo.
echo 打包完成：dist\批量打印工作台.exe
echo 双击即可运行，数据（预设、缓存）会存在 exe 同目录下。
pause
