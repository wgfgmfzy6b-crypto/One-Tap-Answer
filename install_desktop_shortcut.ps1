$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$Target = Join-Path $ProjectRoot "dist\OneTap AI\OneTap AI.exe"
if (-not (Test-Path -LiteralPath $Target)) {
    throw "Build the one-folder executable first: dist\OneTap AI\OneTap AI.exe was not found."
}
$Desktop = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $Desktop "OneTap AI.lnk"
$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $Target
$Shortcut.WorkingDirectory = Split-Path -Parent $Target
$Shortcut.IconLocation = "$Target,0"
$Shortcut.Description = "Local screen answer assistant"
$Shortcut.Save()
Write-Host "Created $ShortcutPath"
