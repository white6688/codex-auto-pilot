$ErrorActionPreference = 'Stop'
$folder = Join-Path $env:LOCALAPPDATA 'Programs\CodexAutoPilot'
$exe = Join-Path $folder 'CodexAutoPilot.exe'
$marker = Join-Path $folder '.autopilot-install'
if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
    throw 'No Codex Auto Pilot installation marker was found.'
}
if (((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    (Get-Content -LiteralPath $marker -Raw).Trim() -ne 'CodexAutoPilot') {
    throw 'Cannot verify installation folder.'
}
& (Join-Path $folder 'stop.ps1') -Installed
$run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$value = Get-ItemPropertyValue -LiteralPath $run -Name CodexAutoPilot -ErrorAction SilentlyContinue
if ($value -in @(('"{0}" --hidden' -f $exe), ('"{0}"' -f $exe), $exe)) {
    Remove-ItemProperty -LiteralPath $run -Name CodexAutoPilot
}
$link = Join-Path ([Environment]::GetFolderPath('Programs')) 'Codex Auto Pilot.lnk'
if (Test-Path -LiteralPath $link) {
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    if ($shortcut.TargetPath -eq $exe) { Remove-Item -LiteralPath $link }
}
foreach ($name in @('CodexAutoPilot.exe', 'start.ps1', 'INSTALL.md', 'THIRD_PARTY.txt', 'stop.ps1', 'uninstall.ps1', '.autopilot-install')) {
    $path = Join-Path $folder $name
    if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path }
}
if (-not (Get-ChildItem -LiteralPath $folder -Force)) {
    [IO.Directory]::Delete($folder, $false)
}
Write-Output 'Uninstalled. Configuration and task records were preserved.'
