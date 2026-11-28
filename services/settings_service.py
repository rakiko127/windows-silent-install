from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from services.models import InstallerError


DEFAULT_SOFTWARE_DIRECTORY = Path.home() / "Downloads" / "WindowsSilentInstall"
LEGACY_SOFTWARE_DIRECTORIES = (
    Path(r"D:\Program Files\WindowsSilentInstall"),
    Path(r"E:\Program Files\WindowsSilentInstall"),
)


class SettingsError(InstallerError):
    """Raised when application settings cannot be loaded or saved."""


@dataclass(frozen=True)
class ApplicationSettings:
    online_download_directory: Path
    offline_package_directory: Path
    software_install_directory: Path


def default_software_directory() -> Path:
    return DEFAULT_SOFTWARE_DIRECTORY


def load_settings(
    settings_path: Path,
    defaults: ApplicationSettings,
    data_directory: Path,
) -> ApplicationSettings:
    if not settings_path.exists():
        return defaults

    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8-sig"))
        if not isinstance(settings, dict):
            raise ValueError("settings file must contain a JSON object")
        online_path = Path(
            settings.get(
                "onlineDownloadDirectory",
                str(defaults.online_download_directory),
            )
        ).expanduser()
        offline_path = Path(
            settings.get(
                "offlinePackageDirectory",
                str(defaults.offline_package_directory),
            )
        ).expanduser()
        install_root = Path(
            settings.get(
                "softwareInstallDirectory",
                str(defaults.software_install_directory),
            )
        ).expanduser()
        if (
            not online_path.is_absolute()
            or not offline_path.is_absolute()
            or not install_root.is_absolute()
        ):
            raise ValueError("configured directories must be absolute paths")
        if online_path == data_directory / "cache":
            online_path = defaults.online_download_directory
        if offline_path == Path.home():
            offline_path = defaults.offline_package_directory
        if any(
            online_path == directory / "OnlineDownloads"
            for directory in LEGACY_SOFTWARE_DIRECTORIES
        ):
            online_path = defaults.online_download_directory
        if any(
            offline_path == directory / "OfflinePackages"
            for directory in LEGACY_SOFTWARE_DIRECTORIES
        ):
            offline_path = defaults.offline_package_directory
    except (OSError, TypeError, ValueError) as exc:
        raise SettingsError(f"Could not load settings '{settings_path}': {exc}") from exc

    return ApplicationSettings(
        online_download_directory=online_path,
        offline_package_directory=offline_path,
        software_install_directory=install_root,
    )


def save_settings(
    settings_path: Path,
    data_directory: Path,
    online_path: str,
    offline_path: str,
    install_root_path: str,
) -> ApplicationSettings:
    online_directory = Path(online_path).expanduser()
    offline_directory = Path(offline_path).expanduser()
    install_root = Path(install_root_path).expanduser()
    if (
        not online_directory.is_absolute()
        or not offline_directory.is_absolute()
        or not install_root.is_absolute()
    ):
        raise SettingsError("在线缓存、离线包和软件安装目录必须是绝对路径。")

    temporary_path: Path | None = None
    try:
        online_directory.mkdir(parents=True, exist_ok=True)
        offline_directory.mkdir(parents=True, exist_ok=True)
        if not online_directory.is_dir():
            raise OSError(f"在线缓存路径不是文件夹：{online_directory}")
        if not offline_directory.is_dir():
            raise OSError(f"离线包选择路径不是文件夹：{offline_directory}")
        data_directory.mkdir(parents=True, exist_ok=True)
        settings = {
            "onlineDownloadDirectory": str(online_directory),
            "offlinePackageDirectory": str(offline_directory),
            "softwareInstallDirectory": str(install_root),
        }
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=".settings.",
            suffix=".tmp",
            dir=data_directory,
            delete=False,
        ) as temporary_file:
            temporary_file.write(json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
            temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, settings_path)
        temporary_path = None
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                raise SettingsError(
                    f"无法保存安装路径设置：{exc}；临时文件清理失败：{cleanup_exc}"
                ) from exc
        raise SettingsError(f"无法保存安装路径设置：{exc}") from exc

    return ApplicationSettings(
        online_download_directory=online_directory,
        offline_package_directory=offline_directory,
        software_install_directory=install_root,
    )
