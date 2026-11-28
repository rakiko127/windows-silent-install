from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class InstallerError(Exception):
    """Raised when a package cannot be validated, downloaded, or installed."""


@dataclass(frozen=True)
class Package:
    id: str
    name: str
    enabled: bool
    file_name: str
    download_url: str
    sha256: str
    silent_args: tuple[str, ...]
    description: str = ""
    installer_type: str = "EXE"
    silent_supported: bool = True
    detection_note: str = ""
    install_path: str = ""
    install_path_arg: str = ""
    offline_path: str = ""
    target_os: str = "未标注"
    target_architecture: str = "未标注"
    detection_name: str = ""


@dataclass(frozen=True)
class InstalledApplication:
    display_name: str
    version: str
    install_location: str
    registry_architecture: str
    publisher: str = ""
    uninstall_string: str = ""
    quiet_uninstall_string: str = ""


@dataclass(frozen=True)
class InstallerDetection:
    installer_type: str
    silent_supported: bool
    silent_args: tuple[str, ...]
    note: str


DEFAULT_INSTALL_ROOT = Path(r"D:\Program Files")
