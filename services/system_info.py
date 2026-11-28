from __future__ import annotations

import ctypes
import os
import platform
import struct
from dataclasses import dataclass

from services.models import Package


@dataclass(frozen=True)
class ComputerInfo:
    computer_name: str
    operating_system: str
    operating_system_family: str
    architecture: str
    processor: str
    logical_processors: str
    memory: str


def detect_computer_info() -> ComputerInfo:
    release, version, _, _ = platform.win32_ver()
    edition = platform.win32_edition() or ""
    build = version.rsplit(".", 1)[-1] if version else ""
    try:
        build_number = int(build)
    except ValueError:
        build_number = 0

    if "server" in edition.casefold() or release.casefold().startswith("server"):
        os_family = "Windows Server"
    elif build_number >= 22000:
        os_family = "Windows 11"
    elif release == "10" or build_number >= 10240:
        os_family = "Windows 10"
    else:
        os_family = f"Windows {release or platform.release()}"
    os_details = f"{edition} " if edition else ""
    version_details = f"版本 {version}" if version else "版本未知"
    if build:
        version_details += f"，Build {build}"

    machine = platform.machine().upper()
    if machine in {"AMD64", "X86_64"}:
        architecture = "x64"
    elif machine in {"ARM64", "AARCH64"}:
        architecture = "ARM64"
    elif machine in {"X86", "I386", "I486", "I586", "I686"} or struct.calcsize("P") == 4:
        architecture = "x86"
    else:
        architecture = "通用"

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    memory_status = MemoryStatus()
    memory_status.dwLength = ctypes.sizeof(memory_status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory_status)):
        memory = f"{memory_status.ullTotalPhys / 1024**3:.1f} GB"
    else:
        memory = "读取失败"

    return ComputerInfo(
        computer_name=platform.node() or "未知",
        operating_system=f"{os_family} {os_details}({version_details})",
        operating_system_family=os_family,
        architecture=architecture,
        processor=platform.processor() or "未知",
        logical_processors=str(os.cpu_count() or "未知"),
        memory=memory,
    )


def package_compatibility_issues(
    package: Package, computer_info: ComputerInfo
) -> list[str]:
    issues: list[str] = []
    target_os = package.target_os.casefold()
    if target_os not in {"", "未标注"} and "通用" not in target_os:
        if "windows 10/11" in target_os:
            supported_families = {"Windows 10", "Windows 11"}
        else:
            supported_families = {
                family
                for label, family in (
                    ("windows 10", "Windows 10"),
                    ("windows 11", "Windows 11"),
                    ("windows server", "Windows Server"),
                )
                if label in target_os
            }
        if (
            supported_families
            and computer_info.operating_system_family not in supported_families
        ):
            issues.append(
                f"目标系统为「{package.target_os}」，当前系统为"
                f"「{computer_info.operating_system_family}」。"
            )

    target_architecture = package.target_architecture
    if target_architecture not in {"", "未标注", "通用"} and (
        target_architecture.casefold() != computer_info.architecture.casefold()
    ):
        issues.append(
            f"目标架构为「{target_architecture}」，当前架构为"
            f"「{computer_info.architecture}」。"
        )
    return issues
