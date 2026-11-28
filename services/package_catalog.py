from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from pathlib import Path

from services.file_service import sha256_file
from services.models import InstallerError, Package
from services.package_detection import _validate_file_name, detect_installer


def load_packages(manifest_path: Path) -> list[Package]:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerError(f"Cannot read manifest '{manifest_path}': {exc}") from exc

    if not isinstance(manifest, dict) or not isinstance(manifest.get("packages"), list):
        raise InstallerError("Manifest must contain a 'packages' array.")

    packages: list[Package] = []
    package_ids: set[str] = set()
    for index, item in enumerate(manifest["packages"], start=1):
        if not isinstance(item, dict):
            raise InstallerError(f"Package entry {index} must be a JSON object.")

        package_id = item.get("id")
        name = item.get("name")
        file_name = item.get("fileName")
        sha256 = item.get("sha256", "")
        silent_args = item.get("silentArgs")
        enabled = item.get("enabled")
        download_url = item.get("downloadUrl", "")
        description = item.get("description", "")
        installer_type = item.get(
            "installerType",
            Path(file_name).suffix.upper().lstrip(".")
            if isinstance(file_name, str)
            else "Unknown",
        )
        silent_supported = item.get("silentSupported", bool(silent_args))
        detection_note = item.get("detectionNote", "")
        install_path = item.get("installPath", "")
        install_path_arg = item.get("installPathArg", "")
        offline_path = item.get("offlinePath", "")
        target_os = item.get("targetOS", "未标注")
        target_architecture = item.get("targetArchitecture", "未标注")
        detection_name = item.get("detectionName", "")
        if not isinstance(package_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", package_id):
            raise InstallerError(f"Package entry {index} has an invalid id.")
        if package_id in package_ids:
            raise InstallerError(f"Duplicate package id: {package_id}")
        package_ids.add(package_id)
        if not isinstance(name, str) or not name.strip():
            raise InstallerError(f"{package_id}: name must be a non-empty string.")
        if not isinstance(enabled, bool):
            raise InstallerError(f"{package_id}: enabled must be true or false.")
        if not isinstance(file_name, str) or not file_name.strip():
            raise InstallerError(f"{package_id}: fileName must be a non-empty string.")
        _validate_file_name(file_name, name)
        if not isinstance(download_url, str):
            raise InstallerError(f"{package_id}: downloadUrl must be a string.")
        if download_url:
            parsed_url = urllib.parse.urlsplit(download_url)
            if parsed_url.scheme.lower() != "https" or not parsed_url.netloc:
                raise InstallerError(f"{package_id}: downloadUrl must be an HTTPS URL.")
        if not isinstance(sha256, str) or (
            not download_url and not re.fullmatch(r"[A-Fa-f0-9]{64}", sha256)
        ):
            raise InstallerError(
                f"{package_id}: offline packages require a SHA-256 with exactly 64 hex characters."
            )
        if not isinstance(silent_args, list) or not all(
            isinstance(argument, str) for argument in silent_args
        ):
            raise InstallerError(f"{package_id}: silentArgs must be an array of strings.")
        if not isinstance(description, str):
            raise InstallerError(f"{package_id}: description must be a string.")
        if not isinstance(installer_type, str) or not installer_type.strip():
            raise InstallerError(f"{package_id}: installerType must be a non-empty string.")
        if not isinstance(silent_supported, bool):
            raise InstallerError(f"{package_id}: silentSupported must be true or false.")
        if not isinstance(detection_note, str):
            raise InstallerError(f"{package_id}: detectionNote must be a string.")
        if not isinstance(install_path, str) or any(
            ord(char) < 32 for char in install_path
        ):
            raise InstallerError(f"{package_id}: installPath must be a valid path string.")
        if not isinstance(install_path_arg, str):
            raise InstallerError(f"{package_id}: installPathArg must be a string.")
        if install_path_arg and (
            install_path_arg.count("{path}") != 1
            or "{" in install_path_arg.replace("{path}", "")
            or "}" in install_path_arg.replace("{path}", "")
        ):
            raise InstallerError(
                f"{package_id}: installPathArg must contain exactly one '{{path}}' placeholder."
            )
        if not isinstance(offline_path, str) or any(
            ord(char) < 32 for char in offline_path
        ):
            raise InstallerError(f"{package_id}: offlinePath must be a valid path string.")
        try:
            _validate_target_compatibility(target_os, target_architecture)
        except InstallerError as exc:
            raise InstallerError(f"{package_id}: {exc}") from exc
        if not isinstance(detection_name, str) or any(
            ord(char) < 32 for char in detection_name
        ):
            raise InstallerError(f"{package_id}: detectionName must be a valid string.")

        packages.append(
            Package(
                id=package_id,
                name=name.strip(),
                enabled=enabled,
                file_name=file_name,
                download_url=download_url,
                sha256="" if download_url else sha256.lower(),
                silent_args=tuple(silent_args),
                description=description.strip(),
                installer_type=installer_type.strip(),
                silent_supported=silent_supported,
                detection_note=detection_note.strip(),
                install_path=install_path,
                install_path_arg=install_path_arg,
                offline_path=offline_path,
                target_os=target_os.strip(),
                target_architecture=target_architecture.strip(),
                detection_name=detection_name.strip(),
            )
        )

    return packages


def update_package_settings(
    manifest_path: Path,
    package_id: str,
    *,
    download_url: str,
    sha256: str,
    silent_args: tuple[str, ...],
    install_path: str,
    install_path_arg: str,
    target_os: str | None = None,
    target_architecture: str | None = None,
    detection_name: str | None = None,
) -> None:
    if download_url:
        parsed_url = urllib.parse.urlsplit(download_url)
        if parsed_url.scheme.lower() != "https" or not parsed_url.netloc:
            raise InstallerError("Online download URL must be an absolute HTTPS URL.")
    if any(not isinstance(argument, str) for argument in silent_args):
        raise InstallerError("Silent arguments must be text values.")
    if target_os is not None or target_architecture is not None:
        _validate_target_compatibility(
            target_os if target_os is not None else "未标注",
            target_architecture
            if target_architecture is not None
            else "未标注",
        )
    if detection_name is not None and (
        not isinstance(detection_name, str)
        or any(ord(char) < 32 for char in detection_name)
    ):
        raise InstallerError("Installed application match name must be valid text.")
    if any(ord(char) < 32 for char in install_path):
        raise InstallerError("Install path cannot contain control characters.")
    if install_path_arg and (
        install_path_arg.count("{path}") != 1
        or "{" in install_path_arg.replace("{path}", "")
        or "}" in install_path_arg.replace("{path}", "")
    ):
        raise InstallerError("Install path argument template must contain exactly one {path}.")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerError(f"Cannot read manifest '{manifest_path}': {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("packages"), list):
        raise InstallerError("Manifest must contain a 'packages' array.")

    matches = [
        item
        for item in manifest["packages"]
        if isinstance(item, dict) and item.get("id") == package_id
    ]
    if len(matches) != 1:
        raise InstallerError(f"Package '{package_id}' was not found uniquely in the manifest.")

    package_data = matches[0]
    if not isinstance(sha256, str) or (
        not download_url and not re.fullmatch(r"[A-Fa-f0-9]{64}", sha256)
    ):
        raise InstallerError(
            "Offline packages require a SHA-256 with exactly 64 hexadecimal characters."
        )
    package_data["downloadUrl"] = download_url
    package_data["sha256"] = "" if download_url else sha256.lower()
    package_data.pop("trustOnFirstUse", None)
    package_data["silentArgs"] = list(silent_args)
    package_data["installPath"] = install_path
    package_data["installPathArg"] = install_path_arg
    if target_os is not None:
        package_data["targetOS"] = target_os.strip()
    if target_architecture is not None:
        package_data["targetArchitecture"] = target_architecture
    if detection_name is not None:
        package_data["detectionName"] = detection_name.strip()

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{manifest_path.name}.",
            suffix=".tmp",
            dir=manifest_path.parent,
            delete=False,
        ) as temporary_file:
            temporary_file.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, manifest_path)
        temporary_path = None
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                raise InstallerError(
                    f"Could not save package settings: {exc}. "
                    f"Temporary file cleanup failed: {cleanup_exc}"
                ) from exc
        raise InstallerError(f"Could not save package settings: {exc}") from exc


def remove_packages(manifest_path: Path, package_ids: set[str]) -> list[str]:
    if not package_ids:
        raise InstallerError("Select at least one package to remove.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerError(f"Cannot read manifest '{manifest_path}': {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("packages"), list):
        raise InstallerError("Manifest must contain a 'packages' array.")

    matching = [
        item
        for item in manifest["packages"]
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and item["id"] in package_ids
    ]
    matched_ids = {item["id"] for item in matching}
    missing_ids = package_ids - matched_ids
    if missing_ids:
        raise InstallerError(
            "The following packages were not found in the manifest: "
            + ", ".join(sorted(missing_ids))
        )

    removed_names = [
        str(item.get("name", item["id"]))
        for item in matching
    ]
    manifest["packages"] = [
        item
        for item in manifest["packages"]
        if not (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"] in package_ids
        )
    ]

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{manifest_path.name}.",
            suffix=".tmp",
            dir=manifest_path.parent,
            delete=False,
        ) as temporary_file:
            temporary_file.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, manifest_path)
        temporary_path = None
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                raise InstallerError(
                    f"Could not remove selected packages: {exc}. "
                    f"Temporary file cleanup failed: {cleanup_exc}"
                ) from exc
        raise InstallerError(f"Could not remove selected packages: {exc}") from exc

    return removed_names


def _validate_target_compatibility(target_os: str, target_architecture: str) -> None:
    if (
        not isinstance(target_os, str)
        or not target_os.strip()
        or any(ord(char) < 32 for char in target_os)
    ):
        raise InstallerError("Target operating system must be a non-empty value.")
    if not isinstance(target_architecture, str) or target_architecture not in {
        "x86",
        "x64",
        "ARM64",
        "通用",
        "未标注",
    }:
        raise InstallerError(
            "Target architecture must be x86, x64, ARM64, 通用, or 未标注."
        )


def add_online_package(
    manifest_path: Path,
    *,
    package_id: str,
    name: str,
    file_name: str,
    download_url: str,
    sha256: str = "",
    installer_type: str,
    silent_supported: bool,
    silent_args: tuple[str, ...],
    detection_note: str = "Silent support and parameters must be confirmed with the software vendor.",
    target_os: str = "未标注",
    target_architecture: str = "未标注",
    detection_name: str | None = None,
) -> Package:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", package_id):
        raise InstallerError("Package id may contain only letters, numbers, '.', '_' and '-'.")
    if not name.strip():
        raise InstallerError("Software name cannot be empty.")
    _validate_file_name(file_name, name)
    parsed_url = urllib.parse.urlsplit(download_url)
    if parsed_url.scheme.lower() != "https" or not parsed_url.netloc:
        raise InstallerError("Online download URL must be an absolute HTTPS URL.")
    if not isinstance(sha256, str):
        raise InstallerError("SHA-256 must be a text value.")
    if not installer_type.strip():
        raise InstallerError("Installer type cannot be empty.")
    if not isinstance(silent_supported, bool):
        raise InstallerError("Silent support selection must be true or false.")
    if not all(isinstance(argument, str) for argument in silent_args):
        raise InstallerError("Silent arguments must be text values.")
    _validate_target_compatibility(target_os, target_architecture)
    if detection_name is not None and (
        not isinstance(detection_name, str)
        or any(ord(char) < 32 for char in detection_name)
    ):
        raise InstallerError("Installed application match name must be valid text.")
    if silent_supported and not silent_args:
        raise InstallerError("Enter the vendor-confirmed silent arguments or classify as manual.")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerError(f"Cannot read manifest '{manifest_path}': {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("packages"), list):
        raise InstallerError("Manifest must contain a 'packages' array.")
    if any(
        isinstance(item, dict) and item.get("id") == package_id
        for item in manifest["packages"]
    ):
        raise InstallerError(f"Package id '{package_id}' already exists.")

    manifest["packages"].append(
        {
            "id": package_id,
            "name": name.strip(),
            "enabled": True,
            "fileName": file_name,
            "downloadUrl": download_url,
            "sha256": "",
            "silentArgs": list(silent_args),
            "description": "Added from the online installation screen",
            "installerType": installer_type.strip(),
            "silentSupported": silent_supported,
            "detectionNote": detection_note,
            "installPath": "",
            "installPathArg": "",
            "offlinePath": "",
            "targetOS": target_os.strip(),
            "targetArchitecture": target_architecture,
            "detectionName": (detection_name or name).strip(),
        }
    )

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{manifest_path.name}.",
            suffix=".tmp",
            dir=manifest_path.parent,
            delete=False,
        ) as temporary_file:
            temporary_file.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, manifest_path)
        temporary_path = None
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                raise InstallerError(
                    f"Could not add online package: {exc}. "
                    f"Temporary file cleanup failed: {cleanup_exc}"
                ) from exc
        raise InstallerError(f"Could not add online package: {exc}") from exc

    return next(
        package for package in load_packages(manifest_path) if package.id == package_id
    )


def _software_name_from_file_name(file_name: str) -> str:
    stem = Path(file_name).stem
    stem = re.sub(
        r"(?i)(?:[\s._-]*(?:setup|installer|install|x64|x86|arm64|amd64|win64|win32))+$",
        "",
        stem,
    )
    name = re.sub(r"[\s._-]+", " ", stem).strip()
    return name or Path(file_name).stem


def add_online_package_from_url(
    manifest_path: Path,
    cache_directory: Path,
    download_url: str,
    *,
    target_os: str = "未标注",
    target_architecture: str = "未标注",
) -> Package:
    try:
        parsed_url = urllib.parse.urlsplit(download_url)
    except ValueError as exc:
        raise InstallerError("Online download URL is invalid.") from exc
    if parsed_url.scheme.lower() != "https" or not parsed_url.netloc:
        raise InstallerError("Online download URL must be an absolute HTTPS URL.")

    existing_ids = {package.id for package in load_packages(manifest_path)}
    try:
        cache_directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InstallerError(f"Could not create download cache directory: {exc}") from exc
    request = urllib.request.Request(
        download_url,
        headers={"User-Agent": "WindowsSilentInstall/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            final_url = urllib.parse.urlsplit(response.geturl())
            if final_url.scheme.lower() != "https":
                raise InstallerError("Download redirected to a non-HTTPS URL.")

            disposition = Message()
            content_disposition = response.headers.get("Content-Disposition")
            if content_disposition:
                disposition["Content-Disposition"] = content_disposition
            remote_name = disposition.get_filename()
            if not remote_name:
                remote_name = Path(urllib.parse.unquote(final_url.path)).name
            if not remote_name:
                remote_name = Path(urllib.parse.unquote(parsed_url.path)).name
            file_name = remote_name.replace("\\", "/").rsplit("/", 1)[-1]
            file_name = urllib.parse.unquote(file_name).strip()
            if not file_name:
                raise InstallerError(
                    "The download URL did not provide a usable installer file name."
                )
            _validate_file_name(file_name, "Downloaded package")

            with tempfile.TemporaryDirectory(
                prefix=".online-import-", dir=cache_directory
            ) as temporary_directory:
                temporary_path = Path(temporary_directory) / file_name
                with temporary_path.open("wb") as downloaded_file:
                    while True:
                        chunk = response.read(1024 * 256)
                        if not chunk:
                            break
                        downloaded_file.write(chunk)

                detection = detect_installer(temporary_path)
                if detection.installer_type in {
                    "Unknown / invalid installer",
                    "Invalid MSIX/AppX package",
                }:
                    raise InstallerError(
                        f"Downloaded file is not a recognized Windows installer: {file_name}"
                    )

                package_name = _software_name_from_file_name(file_name)
                cache_path = cache_directory / file_name
                os.replace(temporary_path, cache_path)
    except InstallerError:
        raise
    except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError) as exc:
        raise InstallerError(f"Could not download and inspect package: {exc}") from exc

    base_id = re.sub(r"[^A-Za-z0-9._-]+", "-", package_name).strip("._-").lower()
    if not base_id:
        base_id = "package"
    package_id = base_id
    suffix = 2
    while package_id in existing_ids:
        package_id = f"{base_id}-{suffix}"
        suffix += 1

    note = detection.note
    return add_online_package(
        manifest_path,
        package_id=package_id,
        name=package_name,
        file_name=file_name,
        download_url=download_url,
        sha256="",
        installer_type=detection.installer_type,
        silent_supported=detection.silent_supported,
        silent_args=detection.silent_args,
        detection_note=note,
        target_os=target_os,
        target_architecture=target_architecture,
    )


def register_offline_installer(
    source: Path,
    manifest_path: Path,
    *,
    target_os: str = "未标注",
    target_architecture: str = "未标注",
    detection_name: str | None = None,
) -> Package:
    _validate_target_compatibility(target_os, target_architecture)
    if detection_name is not None and (
        not detection_name.strip()
        or any(ord(char) < 32 for char in detection_name)
    ):
        raise InstallerError("Installed application match name must be valid text.")
    registered_detection_name = (
        detection_name.strip() if detection_name is not None else None
    )
    detection = detect_installer(source)
    try:
        source_path = source.resolve(strict=True)
    except OSError as exc:
        raise InstallerError(f"Cannot access selected installer '{source}': {exc}") from exc
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerError(f"Cannot read manifest '{manifest_path}': {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("packages"), list):
        raise InstallerError("Manifest must contain a 'packages' array.")

    for existing in manifest["packages"]:
        if not isinstance(existing, dict):
            continue
        existing_path = existing.get("offlinePath")
        if not isinstance(existing_path, str) or not existing_path:
            continue
        try:
            if os.path.normcase(str(Path(existing_path).resolve())) == os.path.normcase(
                str(source_path)
            ):
                existing_id = existing.get("id")
                registered = next(
                    (
                        package
                        for package in load_packages(manifest_path)
                        if package.id == existing_id
                    ),
                    None,
                )
                if registered:
                    if (
                        registered.target_os != target_os.strip()
                        or registered.target_architecture != target_architecture
                        or (
                            registered_detection_name is not None
                            and registered.detection_name
                            != registered_detection_name
                        )
                    ):
                        update_package_settings(
                            manifest_path,
                            registered.id,
                            download_url=registered.download_url,
                            sha256=registered.sha256,
                            silent_args=registered.silent_args,
                            install_path=registered.install_path,
                            install_path_arg=registered.install_path_arg,
                            target_os=target_os,
                            target_architecture=target_architecture,
                            detection_name=registered_detection_name,
                        )
                        return next(
                            package
                            for package in load_packages(manifest_path)
                            if package.id == registered.id
                        )
                    return registered
        except OSError:
            continue

    name = source_path.stem.strip() or "Selected installer"
    base_id = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "imported"
    existing_ids = {
        item.get("id")
        for item in manifest["packages"]
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    package_id = base_id
    suffix = 2
    while package_id in existing_ids:
        package_id = f"{base_id}-{suffix}"
        suffix += 1

    file_name = source_path.name
    digest = sha256_file(source_path)
    temporary_manifest_path: Path | None = None
    try:
        manifest["packages"].append(
            {
                "id": package_id,
                "name": name,
                "enabled": True,
                "fileName": file_name,
                "downloadUrl": "",
                "sha256": digest,
                "silentArgs": list(detection.silent_args),
                "description": "Imported from a local installer",
                "installerType": detection.installer_type,
                "silentSupported": detection.silent_supported,
                "detectionNote": detection.note,
                "offlinePath": str(source_path),
                "installPath": "",
                "installPathArg": "",
                "targetOS": target_os.strip(),
                "targetArchitecture": target_architecture,
                "detectionName": registered_detection_name or name,
            }
        )

        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{manifest_path.name}.",
            suffix=".tmp",
            dir=manifest_path.parent,
            delete=False,
        ) as temporary_manifest:
            temporary_manifest.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            temporary_manifest_path = Path(temporary_manifest.name)
        os.replace(temporary_manifest_path, manifest_path)
        temporary_manifest_path = None
    except (OSError, TypeError, ValueError) as exc:
        cleanup_message = ""
        if temporary_manifest_path is not None:
            try:
                temporary_manifest_path.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                cleanup_message = f" Temporary file cleanup failed: {cleanup_exc}"
        raise InstallerError(
            f"Could not register '{source_path.name}': {exc}.{cleanup_message}"
        ) from exc

    return Package(
        id=package_id,
        name=name,
        enabled=True,
        file_name=file_name,
        download_url="",
        sha256=digest,
        silent_args=detection.silent_args,
        description="Imported from a local installer",
        installer_type=detection.installer_type,
        silent_supported=detection.silent_supported,
        detection_note=detection.note,
        install_path="",
        install_path_arg="",
        offline_path=str(source_path),
        target_os=target_os.strip(),
        target_architecture=target_architecture,
        detection_name=registered_detection_name or name,
    )
