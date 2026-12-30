@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    set "PY=python"
)

echo [1/3] 检查 PyInstaller...
"%PY%" -c "import PyInstaller" 2>nul
if errorlevel 1 (
    "%PY%" -m pip install pyinstaller
    if errorlevel 1 (
        echo PyInstaller 安装失败！
        pause
        exit /b 1
    )
)

echo [2/3] 打包单文件 Windows 可执行程序...
"%PY%" -m PyInstaller --noconfirm --clean --noconsole --onefile ^
    --name "如鸢鸢报助手" ^
    --add-data "templates;templates" ^
    --exclude-module PIL ^
    --exclude-module pytest ^
    --exclude-module unittest ^
    gui.py
if errorlevel 1 (
    echo 打包失败！
    pause
    exit /b 1
)

echo [3/3] 整理 Release 压缩包...
if not exist "release" mkdir "release"
powershell -NoProfile -Command ^
    "$stage = 'release\staging'; Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force $stage | Out-Null; Copy-Item 'dist\如鸢鸢报助手.exe' $stage; Copy-Item 'README.md' (Join-Path $stage '使用说明.md'); Copy-Item 'LICENSE' $stage; $zip = 'release\ruyuan-daiban-auto-v2.0.0-windows.zip'; Remove-Item -Force $zip -ErrorAction SilentlyContinue; Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip; Remove-Item -Recurse -Force $stage"

echo.
echo 打包完成！
echo - 单文件程序：dist\如鸢鸢报助手.exe
echo - Release 压缩包：release\ruyuan-daiban-auto-v2.0.0-windows.zip
pause
