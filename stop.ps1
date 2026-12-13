param([switch]$Installed)
$ErrorActionPreference = 'Stop'
$folder = $PSScriptRoot
if ($Installed) {
    $folder = Join-Path $env:LOCALAPPDATA 'Programs\CodexAutoPilot'
} elseif (-not (Test-Path -LiteralPath (Join-Path $folder 'CodexAutoPilot.exe'))) {
    $folder = Join-Path $folder 'dist'
}
$exe = Join-Path $folder 'CodexAutoPilot.exe'
function Test-AutoPilotRunning {
    return [bool](Get-Process -Name CodexAutoPilot -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $exe })
}
if (-not (Test-AutoPilotRunning)) { return }
$request = Start-Process -FilePath $exe -WorkingDirectory $folder -ArgumentList '--quit' -WindowStyle Hidden -PassThru
if (-not $request.WaitForExit(30000) -or $request.ExitCode -ne 0) {
    throw 'Quit request failed. Exit Codex Auto Pilot from its tray icon.'
}
$timer = [Diagnostics.Stopwatch]::StartNew()
while (Test-AutoPilotRunning) {
    if ($timer.Elapsed.TotalSeconds -ge 30) {
        throw 'Codex Auto Pilot is still running. No process was killed.'
    }
    Start-Sleep -Milliseconds 250
}
