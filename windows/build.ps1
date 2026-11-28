# Builds dist\AudioBridge.exe: one file, no console window.
# The ui folder (HTML, CSS, JS) and pywebview are bundled into the exe.
# Usage (from any folder):  powershell -File windows\build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

uv run --with pyinstaller pyinstaller --noconfirm --clean --onefile --windowed `
    --name AudioBridge --distpath dist --workpath build --specpath build `
    --add-data "$PSScriptRoot\ui;ui" --collect-all webview `
    --icon "$PSScriptRoot\ui\icon.ico" `
    --paths "$PSScriptRoot\..\relay" `
    audiobridge_win.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Built $PSScriptRoot\dist\AudioBridge.exe"
