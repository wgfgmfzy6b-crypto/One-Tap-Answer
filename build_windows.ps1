$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectRoot

$PythonExe = $null
$Candidates = @(
    (Join-Path $ProjectRoot ".venv\Scripts\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Python\bin\python.exe")
)
$PythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
if ($PythonCommand) { $Candidates += $PythonCommand.Source }
foreach ($Candidate in $Candidates) {
    if (-not (Test-Path -LiteralPath $Candidate)) { continue }
    $Version = & $Candidate --version 2>&1
    if ($LASTEXITCODE -eq 0 -and "$Version" -match '^Python\s+') {
        $PythonExe = $Candidate
        break
    }
}
if (-not $PythonExe) {
    throw "Python is required to build OneTap AI. Install Python 3.12+ and run this script again."
}

& $PythonExe -m PyInstaller --clean --noconfirm OneTapAI.spec
if ($LASTEXITCODE -ne 0) { throw "The one-folder PyInstaller build failed." }

$StandaloneWork = Join-Path $ProjectRoot "build\standalone"
New-Item -ItemType Directory -Force -Path $StandaloneWork | Out-Null
& $PythonExe -m PyInstaller --clean --noconfirm --windowed --onefile `
    --name "OneTap AI" --icon (Join-Path $ProjectRoot "icon.ico") `
    --add-data "$ProjectRoot\icon.png;." `
    --distpath (Join-Path $ProjectRoot "dist\standalone") `
    --workpath $StandaloneWork --specpath $StandaloneWork main.py
if ($LASTEXITCODE -ne 0) { throw "The standalone PyInstaller build failed." }

& (Join-Path $ProjectRoot "install_desktop_shortcut.ps1")
Write-Host "One-folder: dist\OneTap AI\OneTap AI.exe"
Write-Host "Standalone: dist\standalone\OneTap AI.exe"
