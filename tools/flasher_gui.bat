@echo off
rem 双击启动 AC632N 烧录工具（无控制台窗口）
setlocal
cd /d "%~dp0"

set "PYW=C:\Users\17569\AppData\Local\Programs\Python\Python312\pythonw.exe"
if not exist "%PYW%" (
    for %%P in (pythonw.exe) do set "PYW=%%~$PATH:P"
)
if not exist "%PYW%" (
    echo 找不到 pythonw.exe，请先安装 Python 或修改本文件里的路径
    pause
    exit /b 1
)

start "" "%PYW%" "%~dp0flasher_gui.py" %*