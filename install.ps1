param([switch]$AutoStart, [switch]$Launch)
$ErrorActionPreference = 'Stop'
$source = $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $source 'CodexAutoPilot.exe'))) {
    $source = Join-Path $source 'dist'
}
$files = @('CodexAutoPilot.exe', 'start.ps1', 'stop.ps1', 'uninstall.ps1', 'INSTALL.md', 'THIRD_PARTY.txt')
foreach ($name in $files) {
    if (-not (Test-Path -LiteralPath (Join-Path $source $name) -PathType Leaf)) {
        throw "Missing file: $name. Extract the complete setup archive first."
    }
}
$folder = Join-Path $env:LOCALAPPDATA 'Programs\CodexAutoPilot'
$exe = Join-Path $folder 'CodexAutoPilot.exe'
$menu = [Environment]::GetFolderPath('Programs')
$link = Join-Path $menu 'Codex Auto Pilot.lnk'
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
if ((Test-Path -LiteralPath $link) -and $shortcut.TargetPath -ne $exe) {
    throw 'A different Start Menu shortcut uses this name.'
}
if ($AutoStart) {
    $run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    $existing = Get-ItemPropertyValue -LiteralPath $run -Name CodexAutoPilot -ErrorAction SilentlyContinue
    if ($existing -and $existing -ne ('"{0}" --hidden' -f $exe)) {
        throw 'Another startup entry exists. Disable it before enabling installed startup.'
    }
}
if (Test-Path -LiteralPath $folder) {
    if ((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Refusing to install into a redirected folder.'
    }
    if ((Get-ChildItem -LiteralPath $folder -Force) -and
        -not (Test-Path -LiteralPath (Join-Path $folder '.autopilot-install'))) {
        throw 'The installation folder has unrelated files. Use a clean installation folder.'
    }
}
& (Join-Path $source 'stop.ps1') -Installed
New-Item -ItemType Directory -Path $folder -Force | Out-Null
Set-Content -LiteralPath (Join-Path $folder '.autopilot-install') -Value 'CodexAutoPilot' -Encoding ascii
foreach ($name in $files) {
    Copy-Item -LiteralPath (Join-Path $source $name) -Destination $folder -Force
}
$shortcut.TargetPath = $exe
$shortcut.WorkingDirectory = $folder
$shortcut.Save()
if ($AutoStart) {
    if (-not (Test-Path -LiteralPath $run)) { New-Item -Path $run -Force | Out-Null }
    New-ItemProperty -LiteralPath $run -Name CodexAutoPilot -Value ('"{0}" --hidden' -f $exe) -PropertyType String -Force | Out-Null
}
Write-Output "Installed: $exe"
if ($Launch) { & (Join-Path $folder 'start.ps1') }
