# SoundRipple for Windows: install, update or remove. Nothing here needs admin rights.
#
# It runs the app from its source with uv, so there is no downloaded .exe.
# A "source" is a folder, or an https address, that holds version.json and
# soundripple-source.zip (tools\make_release.py makes both). For a GitHub repository that is
#   https://github.com/Life-Experimentalist/SoundRipple/releases/latest/download
#
#   powershell -File install.ps1 -Source C:\path\to\release      install
#   powershell -File install.ps1 -Update                         update from the saved source
#   powershell -File install.ps1 -Uninstall                      remove (settings are kept)
param(
    [string]$Source = $env:SOUNDRIPPLE_SOURCE,
    [switch]$Update,
    [switch]$Uninstall
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

# tools\make_release.py fills this in when it is given a repository, for the one line install.
$DefaultSource = ""

$Root = if ($env:SOUNDRIPPLE_HOME) { $env:SOUNDRIPPLE_HOME } else { Join-Path $env:LOCALAPPDATA "SoundRipple" }
$MenuDir = if ($env:SOUNDRIPPLE_MENU) { $env:SOUNDRIPPLE_MENU } else { [Environment]::GetFolderPath("Programs") }
$Versions = Join-Path $Root "versions"
$StateFile = Join-Path $Root "install.json"
$Shortcut = Join-Path $MenuDir "SoundRipple.lnk"

function Get-State {
    if (Test-Path $StateFile) { Get-Content $StateFile -Raw | ConvertFrom-Json }
}

function Find-Uv {
    $found = Get-Command uv -ErrorAction SilentlyContinue
    if ($found) { return $found.Source }
    foreach ($path in "$env:USERPROFILE\.local\bin\uv.exe", "$env:LOCALAPPDATA\Microsoft\WinGet\Links\uv.exe") {
        if (Test-Path $path) { return $path }
    }
}

# Copies one file out of the source into $To.
function Get-SourceFile([string]$From, [string]$Name, [string]$To) {
    if ($From -match "^https://") {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri ($From.TrimEnd("/") + "/" + $Name) -OutFile $To
    } elseif ($From -match "^[a-z]+://") {
        throw "The source must be an https address or a folder."
    } else {
        Copy-Item -LiteralPath (Join-Path $From $Name) -Destination $To
    }
}

# uv writes progress to stderr, which Windows PowerShell would otherwise treat as a failure.
function Invoke-Quiet([scriptblock]$Command, [string]$What) {
    $ErrorActionPreference = "Continue"
    $output = & $Command 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ne 0) { throw "$What failed:`n$($output -join "`n")" }
}

function Set-Shortcut([string]$App) {
    New-Item -ItemType Directory -Force $MenuDir | Out-Null
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
    $link.TargetPath = Join-Path $App ".venv\Scripts\pythonw.exe"
    $link.Arguments = "soundripple_win.py"
    $link.WorkingDirectory = $App
    $link.Save()
    # Windows can store the target somewhere other than $App (an install run from a packaged
    # app is redirected), so the icon path is taken from what was actually saved.
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
    $saved = Split-Path (Split-Path (Split-Path $link.TargetPath))
    $link.IconLocation = Join-Path $saved "ui\icon.ico"
    $link.Save()
}

# Only ever removes folders directly inside $Versions. A folder the running app holds open stays.
function Remove-OtherVersions([string[]]$Keep) {
    Get-ChildItem -LiteralPath $Versions -Directory | Where-Object { $Keep -notcontains $_.Name } | ForEach-Object {
        $python = Join-Path $_.FullName "windows\.venv\Scripts\pythonw.exe"
        $inUse = Get-Process pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $python }
        if (-not $inUse) { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    }
}

if ($Uninstall) {
    if (Test-Path $Shortcut) { Remove-Item -LiteralPath $Shortcut -Force }
    if (Test-Path $Versions) { Remove-Item -LiteralPath $Versions -Recurse -Force }
    if (Test-Path $StateFile) { Remove-Item -LiteralPath $StateFile -Force }
    Write-Host "SoundRipple is removed. Your settings in $env:APPDATA\SoundRipple are kept."
    return
}

$state = Get-State
if (-not $Source -and $state) { $Source = $state.source }
if (-not $Source) { $Source = $DefaultSource }
if (-not $Source) { throw "No source given. Use -Source with a release folder or an https address." }
if ($Source -notmatch "^[a-z]+://") { $Source = (Resolve-Path -LiteralPath $Source).Path }

$work = Join-Path ([IO.Path]::GetTempPath()) ("soundripple-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force $work, $Versions | Out-Null
# One install or update at a time.
$lock = [IO.File]::Open((Join-Path $Root "install.lock"), "OpenOrCreate", "ReadWrite", "None")
try {
    Get-SourceFile $Source "version.json" (Join-Path $work "version.json")
    $release = Get-Content (Join-Path $work "version.json") -Raw | ConvertFrom-Json
    if ($release.version -notmatch "^\d+(\.\d+)+$") { throw "The source has no usable version number." }
    if ($release.sha256 -notmatch "^[0-9a-fA-F]{64}$") { throw "The source has no checksum." }
    $name = $release.version + "-" + $release.sha256.Substring(0, 8).ToLower()

    if ($Update -and $state -and [version]$release.version -le [version]$state.version) {
        Write-Host "SoundRipple $($state.version) is up to date."
        return
    }

    $folder = Join-Path $Versions $name
    $app = Join-Path $folder "windows"
    if (-not (Test-Path (Join-Path $folder "installed.ok"))) {
        Write-Host "Getting SoundRipple $($release.version)..."
        $zip = Join-Path $work "soundripple-source.zip"
        Get-SourceFile $Source "soundripple-source.zip" $zip
        if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $release.sha256) {
            throw "The download does not match its checksum, so nothing was installed."
        }

        $uv = Find-Uv
        if (-not $uv) {
            Write-Host "Installing uv, which runs the app..."
            if (Get-Command winget -ErrorAction SilentlyContinue) {
                Invoke-Quiet { winget install --id astral-sh.uv -e --silent --accept-source-agreements --accept-package-agreements } "Installing uv"
            } else {
                Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
            }
            $uv = Find-Uv
            if (-not $uv) { throw "uv was installed but cannot be found. Open a new window and run this again." }
        }

        if (Test-Path $folder) { Remove-Item -LiteralPath $folder -Recurse -Force }
        try {
            Expand-Archive -LiteralPath $zip -DestinationPath $folder
            Write-Host "Setting up (the first time takes a minute or two)..."
            Invoke-Quiet { & $uv sync --frozen --no-dev --directory $app } "Setting up"
            # The new copy has to load before the shortcut moves to it.
            Push-Location $app
            try { Invoke-Quiet { & ".venv\Scripts\python.exe" -c "import api, engine, tray, webview" } "Checking the new version" }
            finally { Pop-Location }
            Set-Content (Join-Path $folder "installed.ok") $release.version -Encoding ascii
        } catch {
            Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
            throw
        }
    }

    Set-Shortcut $app
    $previous = if ($state -and $state.folder -ne $name) { $state.folder } elseif ($state) { $state.previous }
    $json = @{ source = $Source; version = $release.version; folder = $name; previous = $previous } | ConvertTo-Json
    [IO.File]::WriteAllText($StateFile, $json)
    Remove-OtherVersions @($name, $previous)
    Write-Host "SoundRipple $($release.version) is installed. Open it from the Start menu."
    if ($state) { Write-Host "If it is open now, quit it from the tray and open it again to use this version." }
} finally {
    $lock.Dispose()
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
