# Build from the project root with Python 3.13 on Windows.
param([string]$OutputDirectory = 'dist')

$ErrorActionPreference = 'Stop'
$oldPath = $env:PYTHONPATH
Push-Location -LiteralPath $PSScriptRoot
try {
    $deps = Join-Path $PSScriptRoot '.local\deps'
    if (Test-Path -LiteralPath $deps) {
        $env:PYTHONPATH = "$deps;$oldPath"
    }
    New-Item -ItemType Directory -Force -Path build | Out-Null
    python -c "from ui import pilot_icon; pilot_icon().save('build/pilot.ico')"
    if ($LASTEXITCODE -ne 0) { throw 'Generating icon failed.' }
    python -m PyInstaller --noconfirm --clean --windowed --onefile --noupx --icon build/pilot.ico `
        --distpath $OutputDirectory --hidden-import pystray._win32 --name CodexAutoPilot main.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

    # Keep distribution notices next to the executable, outside the frozen bundle.
    @'
import importlib.metadata as metadata
from pathlib import Path
import sys

base = Path(sys.base_prefix)
with (Path(sys.argv[1]) / "THIRD_PARTY.txt").open("w", encoding="utf-8") as out:
    for path in [base / "LICENSE.txt", base / "tcl/tk8.6/license.terms"]:
        if path.is_file():
            print(path.name, path.read_text(encoding="utf-8", errors="replace"), sep="\n", file=out)
    for name in ("Pillow", "psutil", "pystray", "six", "PyInstaller"):
        package = metadata.distribution(name)
        print(f"\n{name} {package.version} https://pypi.org/project/{name}/{package.version}/", file=out)
        notices = [f for f in package.files if ".dist-info/" in str(f)
                   and f.name.upper().startswith(("LICENSE", "COPYING"))]
        if not notices:
            raise RuntimeError(f"No license found for {name}")
        for notice in notices:
            print(notice.locate().read_text(encoding="utf-8", errors="replace"), file=out)
'@ | python - $OutputDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Generating third-party notices failed.' }

    Copy-Item -LiteralPath 'install.ps1','start.ps1','stop.ps1','uninstall.ps1','docs\INSTALL.md' -Destination $OutputDirectory -Force
    Push-Location -LiteralPath $OutputDirectory
    try {
        $portable = @('CodexAutoPilot.exe', 'start.ps1', 'stop.ps1', 'INSTALL.md', 'THIRD_PARTY.txt')
        $setup = $portable + @('install.ps1', 'uninstall.ps1')
        Compress-Archive -LiteralPath $portable -DestinationPath CodexAutoPilot-Portable.zip -Force
        Compress-Archive -LiteralPath $setup -DestinationPath CodexAutoPilot-Setup.zip -Force
        Get-FileHash -Algorithm SHA256 -LiteralPath 'CodexAutoPilot.exe','CodexAutoPilot-Portable.zip','CodexAutoPilot-Setup.zip' |
            ForEach-Object { '{0}  {1}' -f $_.Hash, (Split-Path -Leaf $_.Path) } |
            Set-Content -LiteralPath SHA256SUMS.txt -Encoding ascii
        Get-Content -LiteralPath SHA256SUMS.txt
    } finally {
        Pop-Location
    }
} finally {
    $env:PYTHONPATH = $oldPath
    Pop-Location
}
