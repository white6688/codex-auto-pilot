"""Offline release checks for the two archives and the standalone executable."""

import hashlib
import zipfile
from pathlib import Path


def verify(folder):
    expected = {
        "CodexAutoPilot.exe",
        "CodexAutoPilot-Portable.zip",
        "CodexAutoPilot-Setup.zip",
    }
    manifest = {}
    for line in (folder / "SHA256SUMS.txt").read_text("ascii").splitlines():
        hash_hex, name = line.split()
        manifest[name] = hash_hex.lower()
    if manifest.keys() != expected:
        raise ValueError("Unexpected release artifacts")
    files = {
        "CodexAutoPilot.exe",
        "start.ps1",
        "stop.ps1",
        "INSTALL.md",
        "THIRD_PARTY.txt",
    }
    for name, sha in manifest.items():
        artifact = folder / name
        if hashlib.sha256(artifact.read_bytes()).hexdigest() != sha:
            raise ValueError(name)
        if name.endswith(".zip"):
            required = files | (
                {"install.ps1", "uninstall.ps1"} if "Setup" in name else set()
            )
            with zipfile.ZipFile(artifact) as archive:
                if sorted(archive.namelist()) != sorted(required):
                    raise ValueError("Unexpected archive contents")
                for path in required:
                    if archive.read(path) != (folder / path).read_bytes():
                        raise ValueError(path)
        print("PASS", name)


if __name__ == "__main__":
    verify(Path("dist"))
