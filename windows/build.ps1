# Builds dist\SoundRipple.exe: one file, no console window.
# The ui folder (HTML, CSS, JS) and pywebview are bundled into the exe.
# PyInstaller's own modules are left out: they are GPL, and --collect-all webview pulls
# them in through pywebview's build hook, which the app does not use when running.
# Usage (from any folder):  powershell -File windows\build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

uv run --with pyinstaller pyinstaller --noconfirm --clean --onefile --windowed `
    --name SoundRipple --distpath dist --workpath build --specpath build `
    --add-data "$PSScriptRoot\ui;ui" --collect-all webview `
    --exclude-module PyInstaller --exclude-module webview.__pyinstaller `
    --icon "$PSScriptRoot\ui\icon.ico" `
    --paths "$PSScriptRoot\..\relay" `
    soundripple_win.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# License notices ship with the exe. Regenerate them with tools\third_party_licenses.py.
Copy-Item "$PSScriptRoot\THIRD_PARTY_LICENSES.txt", "$PSScriptRoot\..\LICENSE" "$PSScriptRoot\dist"

Write-Host "Built $PSScriptRoot\dist\SoundRipple.exe"
