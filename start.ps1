param([switch]$Hidden)
$ErrorActionPreference = 'Stop'
$folder = $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $folder 'CodexAutoPilot.exe'))) {
    $folder = Join-Path $folder 'dist'
}
$exe = Join-Path $folder 'CodexAutoPilot.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'CodexAutoPilot.exe not found.' }
$options = @{ FilePath = $exe; WorkingDirectory = $folder }
if ($Hidden) { $options.ArgumentList = '--hidden' }
Start-Process @options
