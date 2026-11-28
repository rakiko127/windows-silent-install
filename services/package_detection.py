from __future__ import annotations

import re
from pathlib import Path, PureWindowsPath

from services.models import InstallerDetection, InstallerError


def _validate_file_name(file_name: str, package_name: str) -> None:
    invalid_chars = '<>:"|?*'
    if (
        file_name in {".", ".."}
        or Path(file_name).name != file_name
        or PureWindowsPath(file_name).name != file_name
        or any(char in file_name for char in invalid_chars)
        or any(ord(char) < 32 for char in file_name)
    ):
        raise InstallerError(
            f"{package_name}: fileName must be a plain file name, not a path."
        )


def _contains_binary_marker(file_path: Path, marker: bytes) -> bool:
    marker_variants = (marker, marker.decode("ascii").encode("utf-16le"))
    overlap = max(map(len, marker_variants)) - 1
    tail = b""
    with file_path.open("rb") as package_file:
        while chunk := package_file.read(1024 * 1024):
            data = tail + chunk
            lowered = data.lower()
            if any(candidate.lower() in lowered for candidate in marker_variants):
                return True
            tail = data[-overlap:] if overlap else b""
    return False


def detect_installer(file_path: Path) -> InstallerDetection:
    extension = file_path.suffix.lower()
    try:
        with file_path.open("rb") as installer_file:
            signature = installer_file.read(8)
    except OSError as exc:
        raise InstallerError(f"Cannot inspect '{file_path}': {exc}") from exc

    if extension == ".msi" and signature == bytes.fromhex("D0CF11E0A1B11AE1"):
        return InstallerDetection(
            "MSI", True, ("/qn", "/norestart"), "MSI supports quiet installation."
        )
    if extension == ".msp" and signature == bytes.fromhex("D0CF11E0A1B11AE1"):
        return InstallerDetection(
            "MSP patch", True, ("/qn", "/norestart"), "MSI patches support quiet installation."
        )
    if extension == ".msu" and signature[:4] == b"MSCF":
        return InstallerDetection(
            "Windows Update package (MSU)",
            True,
            ("/quiet", "/norestart"),
            "Windows Update Standalone Installer supports quiet installation.",
        )
    if extension == ".cab" and signature[:4] == b"MSCF":
        return InstallerDetection(
            "Windows CAB package",
            True,
            ("/Quiet", "/NoRestart"),
            "DISM can apply CAB packages without UI.",
        )
    if extension in {".msix", ".appx", ".msixbundle", ".appxbundle"}:
        if signature[:4] == b"PK\x03\x04":
            return InstallerDetection("MSIX/AppX package", False, (), "Package format detected, but deployment is not enabled in this tool.")
        return InstallerDetection("Invalid MSIX/AppX package", False, (), "The file extension is MSIX/AppX, but its package signature is invalid.")
    if extension != ".exe" or signature[:2] != b"MZ":
        return InstallerDetection("Unknown / invalid installer", False, (), "File format could not be verified as a supported installer.")

    if re.fullmatch(
        r"7z\d{4}-(?:x64|arm64)?\.exe", file_path.name, re.IGNORECASE
    ) and _contains_binary_marker(file_path, b"7-Zip"):
        return InstallerDetection(
            "7-Zip EXE",
            True,
            ("/S",),
            "7-Zip's official FAQ documents the case-sensitive /S silent switch.",
        )
    if _contains_binary_marker(file_path, b"Inno Setup Setup Data"):
        return InstallerDetection(
            "Inno Setup EXE",
            True,
            ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"),
            "Inno Setup signature detected; common unattended switches selected.",
        )
    if _contains_binary_marker(file_path, b"Nullsoft Install System"):
        return InstallerDetection(
            "NSIS EXE",
            True,
            ("/S",),
            "NSIS signature detected; its standard silent switch is /S.",
        )
    return InstallerDetection("Unrecognized EXE", False, (), "Silent support and switches cannot be determined safely.")
