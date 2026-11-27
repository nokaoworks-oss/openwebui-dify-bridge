# Open WebUI 起動スクリプト（http://localhost:8080）
$env:DATA_DIR = Join-Path $PSScriptRoot "data"
$env:PYTHONIOENCODING = "utf-8"
& (Join-Path $PSScriptRoot "venv\Scripts\open-webui.exe") serve --host 127.0.0.1 --port 8080
