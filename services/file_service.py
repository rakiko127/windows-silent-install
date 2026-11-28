from __future__ import annotations

import filecmp
import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from services.models import InstallerError


def copy_offline_installer(source: Path, destination_directory: Path) -> Path:
    try:
        source_path = source.resolve(strict=True)
        if not source_path.is_file():
            raise InstallerError(f"所选安装包不是文件：{source_path}")
        destination_directory = destination_directory.expanduser()
        if not destination_directory.is_absolute():
            raise InstallerError("离线安装包目录必须是绝对路径。")
        destination_directory.mkdir(parents=True, exist_ok=True)
        destination_directory = destination_directory.resolve(strict=True)

        index = 1
        while True:
            if index == 1:
                destination_path = destination_directory / source_path.name
            else:
                destination_path = destination_directory / (
                    f"{source_path.stem} ({index}){source_path.suffix}"
                )
            if destination_path.resolve() == source_path:
                return source_path
            if destination_path.exists():
                if index == 1 and destination_path.is_file() and filecmp.cmp(
                    source_path, destination_path, shallow=False
                ):
                    return destination_path.resolve()
                index += 1
                continue

            created_destination = False
            try:
                with source_path.open("rb") as source_file:
                    with destination_path.open("xb") as destination_file:
                        created_destination = True
                        shutil.copyfileobj(source_file, destination_file)
                shutil.copystat(source_path, destination_path)
                return destination_path.resolve()
            except FileExistsError:
                index += 1
            except OSError as exc:
                cleanup_message = ""
                if created_destination:
                    try:
                        destination_path.unlink(missing_ok=True)
                    except OSError as cleanup_exc:
                        cleanup_message = f" 无法清理不完整副本：{cleanup_exc}"
                raise InstallerError(
                    f"复制离线安装包失败：{source_path} -> {destination_path}："
                    f"{exc}.{cleanup_message}"
                ) from exc
    except InstallerError:
        raise
    except OSError as exc:
        raise InstallerError(f"无法访问离线安装包或目标目录：{exc}") from exc


def sha256_file(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as package_file:
        for chunk in iter(lambda: package_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def md5_file(file_path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with file_path.open("rb") as package_file:
        for chunk in iter(lambda: package_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(file_path: Path, expected_sha256: str, package_name: str) -> None:
    if not file_path.is_file():
        raise InstallerError(f"{package_name}: installer file not found: {file_path}")
    actual_sha256 = sha256_file(file_path)
    if actual_sha256.lower() != expected_sha256.lower():
        raise InstallerError(
            f"{package_name}: SHA-256 mismatch. "
            f"Expected {expected_sha256}; received {actual_sha256}."
        )
