@echo off
chcp 65001 >nul
cd /d "%~dp0"

python -c "import yaml,requests,truststore" 2>nul
if errorlevel 1 (
    echo 正在安装依赖...
    python -m pip install -q pyyaml requests truststore --disable-pip-version-check
)

set SRC=sources.txt
if exist sources_fixed.txt set SRC=sources_fixed.txt

python pool_grabber.py --sources %SRC% --outdir output --threads 20
echo.
echo 输出目录: %cd%\output
pause
