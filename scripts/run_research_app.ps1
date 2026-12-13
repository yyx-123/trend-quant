$ErrorActionPreference = "Stop"
# 本地投研应用：独立 Research SQLite，仅监听 127.0.0.1:8001（不要暴露到局域网）
if ($PSScriptRoot) { Set-Location (Split-Path $PSScriptRoot -Parent) }
$env:PYTHONPATH = "src"
& .venv\Scripts\python.exe -m research_app
