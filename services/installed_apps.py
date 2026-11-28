from __future__ import annotations

import os
import re
import subprocess
from pathlib import PureWindowsPath
import winreg

from services.models import InstalledApplication, InstallerError, Package


UNINSTALL_REGISTRY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
_PRODUCT_CODE_PATTERN = re.compile(
    r"(?i)(?:/i|/x|/package|/uninstall)\s*"
    r"({[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}}|"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)


def _read_registry_value(
    key: winreg.HKEYType, name: str, default: object = ""
) -> object:
    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return default


def list_installed_applications() -> list[InstalledApplication]:
    registry_entries: list[InstalledApplication] = []
    seen_entries: set[tuple[str, str, str, str, str]] = set()

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view_flag, registry_architecture in (
            (winreg.KEY_WOW64_64KEY, "64 位注册表"),
            (winreg.KEY_WOW64_32KEY, "32 位注册表"),
        ):
            try:
                root_key = winreg.OpenKey(
                    hive,
                    UNINSTALL_REGISTRY_PATH,
                    0,
                    winreg.KEY_READ | view_flag,
                )
            except OSError:
                continue
            with root_key:
                index = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(root_key, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(
                            root_key, subkey_name, 0, winreg.KEY_READ
                        ) as application_key:
                            display_name = _read_registry_value(
                                application_key, "DisplayName"
                            )
                            if (
                                not isinstance(display_name, str)
                                or not display_name.strip()
                            ):
                                continue
                            if _read_registry_value(
                                application_key, "SystemComponent", 0
                            ) == 1:
                                continue
                            version = _read_registry_value(
                                application_key, "DisplayVersion"
                            )
                            install_location = _read_registry_value(
                                application_key, "InstallLocation"
                            )
                            publisher = _read_registry_value(
                                application_key, "Publisher"
                            )
                            uninstall_string = _read_registry_value(
                                application_key, "UninstallString"
                            )
                            quiet_uninstall_string = _read_registry_value(
                                application_key, "QuietUninstallString"
                            )
                    except OSError:
                        continue

                    entry = InstalledApplication(
                        display_name=display_name.strip(),
                        version=str(version).strip() if version else "版本未知",
                        install_location=(
                            str(install_location).strip()
                            if install_location
                            else ""
                        ),
                        registry_architecture=registry_architecture,
                        publisher=str(publisher).strip() if publisher else "",
                        uninstall_string=(
                            str(uninstall_string).strip()
                            if uninstall_string
                            else ""
                        ),
                        quiet_uninstall_string=(
                            str(quiet_uninstall_string).strip()
                            if quiet_uninstall_string
                            else ""
                        ),
                    )
                    entry_key = (
                        entry.display_name.casefold(),
                        entry.version,
                        entry.install_location.casefold(),
                        entry.uninstall_string.casefold(),
                        entry.quiet_uninstall_string.casefold(),
                    )
                    if entry_key not in seen_entries:
                        seen_entries.add(entry_key)
                        registry_entries.append(entry)

    return sorted(
        registry_entries,
        key=lambda entry: (entry.display_name.casefold(), entry.version.casefold()),
    )


def uninstall_application(application: InstalledApplication) -> int:
    uninstall_command = (
        application.uninstall_string or application.quiet_uninstall_string
    )
    if not uninstall_command:
        raise InstallerError(
            f"{application.display_name}: Windows has no registered uninstall command."
        )

    command = os.path.expandvars(uninstall_command).strip()
    executable_match = re.match(r'^\s*"([^"]+)"|^\s*(\S+)', command)
    if executable_match:
        executable = executable_match.group(1) or executable_match.group(2)
        if PureWindowsPath(executable).name.casefold() in {
            "msiexec",
            "msiexec.exe",
        }:
            product_code_match = _PRODUCT_CODE_PATTERN.search(command)
            if not product_code_match:
                raise InstallerError(
                    f"{application.display_name}: the registered Windows Installer "
                    "command has no product code."
                )
            command = ["msiexec.exe", "/x", product_code_match.group(1)]

    try:
        process = subprocess.Popen(command, shell=False)
    except OSError as exc:
        raise InstallerError(
            f"{application.display_name}: could not start the uninstaller: {exc}"
        ) from exc
    try:
        return process.wait()
    except OSError as exc:
        raise InstallerError(
            f"{application.display_name}: could not wait for the uninstaller: {exc}"
        ) from exc


def find_installed_applications(
    packages: list[Package],
) -> dict[str, InstalledApplication]:
    registry_entries = list_installed_applications()

    installed: dict[str, InstalledApplication] = {}
    for package in packages:
        expected_name = re.sub(
            r"[^a-z0-9]+",
            "",
            (package.detection_name or package.name).casefold(),
        )
        if not expected_name:
            continue
        matching_entries: list[tuple[int, InstalledApplication]] = []
        for entry in registry_entries:
            installed_name = re.sub(r"[^a-z0-9]+", "", entry.display_name.casefold())
            if installed_name == expected_name:
                matching_entries.append((2, entry))
            elif len(expected_name) >= 4 and installed_name.startswith(expected_name):
                matching_entries.append((1, entry))
        if matching_entries:
            matching_entries.sort(
                key=lambda match: (match[0], len(match[1].display_name)),
                reverse=True,
            )
            installed[package.id] = matching_entries[0][1]
    return installed
