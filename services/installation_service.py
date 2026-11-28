from __future__ import annotations

import ctypes
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from ctypes import wintypes
from pathlib import Path

from services.file_service import verify_file
from services.models import DEFAULT_INSTALL_ROOT, InstallerError, Package
from services.package_detection import detect_installer


def default_install_path(
    package: Package, install_root: Path = DEFAULT_INSTALL_ROOT
) -> Path:
    if package.install_path:
        return Path(package.install_path).expanduser()

    if package.installer_type == "7-Zip EXE":
        folder_name = "7z"
    else:
        folder_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", package.name).strip(" .")
        if not folder_name:
            folder_name = Path(package.file_name).stem
        if re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", folder_name, re.IGNORECASE):
            folder_name = f"_{folder_name}"

    return install_root / folder_name


def default_install_path_arg(package: Package) -> str:
    if package.install_path_arg:
        return package.install_path_arg
    if package.installer_type == "7-Zip EXE":
        return '/D="{path}"'
    if package.installer_type == "NSIS EXE":
        return "/D={path}"
    if package.installer_type == "Inno Setup EXE":
        return '/DIR="{path}"'
    return ""


def _prepare_install_path_argument(package: Package) -> str | None:
    if not package.install_path:
        return None
    install_path_arg = default_install_path_arg(package)
    if not install_path_arg:
        raise InstallerError(
            f"{package.name}: 当前路径设置错误，未配置安装路径参数模板 "
            "(no installPathArg template configured)；请先编辑并保存安装参数。"
        )

    install_path = Path(package.install_path).expanduser()
    if not install_path.is_absolute():
        raise InstallerError(
            f"{package.name}: 当前文件路径设置错误，安装路径必须是绝对路径：{install_path}"
        )
    if not install_path.parent.is_dir():
        raise InstallerError(
            f"{package.name}: 当前文件路径设置错误，父目录不存在：{install_path.parent}"
        )
    try:
        if install_path.exists():
            if not install_path.is_dir():
                raise InstallerError(
                    f"{package.name}: 当前文件路径设置错误，目标路径不是文件夹：{install_path}"
                )
        else:
            install_path.mkdir()
    except OSError as exc:
        raise InstallerError(
            f"{package.name}: 当前文件路径设置错误，无法创建目标文件夹 "
            f"{install_path}：{exc}"
        ) from exc

    return install_path_arg.replace("{path}", str(install_path))


def _is_valid_installer_file(file_path: Path) -> bool:
    detection = detect_installer(file_path)
    return detection.installer_type not in {
        "Unknown / invalid installer",
        "Invalid MSIX/AppX package",
    }


def _download_installer(package: Package, cache_directory: Path) -> Path:
    if not package.download_url:
        raise InstallerError(f"{package.name}: no HTTPS downloadUrl is configured.")

    parsed_url = urllib.parse.urlsplit(package.download_url)
    if parsed_url.scheme.lower() != "https" or not parsed_url.netloc:
        raise InstallerError(f"{package.name}: downloadUrl must be an HTTPS URL.")

    cache_directory.mkdir(parents=True, exist_ok=True)
    cached_path = cache_directory / package.file_name
    if cached_path.is_file():
        try:
            valid_cached_installer = _is_valid_installer_file(cached_path)
        except InstallerError:
            valid_cached_installer = False
        if valid_cached_installer:
            return cached_path
    request = urllib.request.Request(
        package.download_url,
        headers={"User-Agent": "WindowsSilentInstall/1.0"},
    )
    temporary_path: Path | None = None
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            final_url = urllib.parse.urlsplit(response.geturl())
            if final_url.scheme.lower() != "https":
                raise InstallerError(f"{package.name}: download redirected to a non-HTTPS URL.")

            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=f".{package.file_name}.",
                suffix=f".part{Path(package.file_name).suffix}",
                dir=cache_directory,
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    temporary_file.write(chunk)

        if temporary_path is None:
            raise InstallerError(f"{package.name}: download did not produce an installer file.")
        if not _is_valid_installer_file(temporary_path):
            raise InstallerError(
                f"{package.name}: the downloaded file is not a valid supported installer "
                "(the server may have returned an HTML verification page)."
            )
        os.replace(temporary_path, cached_path)
    except (OSError, urllib.error.URLError) as exc:
        raise InstallerError(f"{package.name}: download or cache operation failed: {exc}") from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as exc:
                raise InstallerError(
                    f"{package.name}: could not remove temporary download '{temporary_path}': {exc}"
                ) from exc

    return cached_path


def install_package(
    package: Package,
    mode: str,
    app_directory: Path,
    cache_directory: Path,
) -> int:
    if not package.silent_supported:
        raise InstallerError(
            f"{package.name}: silent installation is not supported or could not be verified."
        )

    silent_args = list(package.silent_args)
    install_path_argument = _prepare_install_path_argument(package)
    if install_path_argument:
        silent_args.append(install_path_argument)

    if mode == "offline":
        installer_path = (
            Path(package.offline_path)
            if package.offline_path
            else app_directory / "offline" / package.file_name
        )
        verify_file(installer_path, package.sha256, package.name)
    elif mode == "online":
        installer_path = _download_installer(package, cache_directory)
    else:
        raise InstallerError(f"Unsupported installation mode: {mode}")

    if package.installer_type == "MSI":
        command = ["msiexec.exe", "/i", str(installer_path), *silent_args]
    elif package.installer_type == "MSP patch":
        command = ["msiexec.exe", "/p", str(installer_path), *silent_args]
    elif package.installer_type == "Windows Update package (MSU)":
        command = ["wusa.exe", str(installer_path), *silent_args]
    elif package.installer_type == "Windows CAB package":
        command = [
            "dism.exe",
            "/Online",
            "/Add-Package",
            f"/PackagePath:{installer_path}",
            *silent_args,
        ]
    else:
        command = [str(installer_path), *silent_args]

    try:
        result = subprocess.run(
            command,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            shell=False,
        )
    except OSError as exc:
        raise InstallerError(f"{package.name}: could not start installer: {exc}") from exc

    if result.returncode not in {0, 1641, 3010}:
        raise InstallerError(f"{package.name}: installer exited with code {result.returncode}.")
    return result.returncode


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _launch_associated_file_and_wait(installer_path: Path, package_name: str) -> int:
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    execute = _ShellExecuteInfo()
    execute.cbSize = ctypes.sizeof(execute)
    execute.fMask = 0x00000040
    execute.lpVerb = "open"
    execute.lpFile = str(installer_path)
    execute.lpDirectory = str(installer_path.parent)
    execute.nShow = 1

    shell_execute_ex = shell32.ShellExecuteExW
    shell_execute_ex.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell_execute_ex.restype = wintypes.BOOL
    if not shell_execute_ex(ctypes.byref(execute)):
        error = ctypes.get_last_error()
        raise InstallerError(
            f"{package_name}: could not open the installer: "
            f"{ctypes.FormatError(error).strip()}"
        )
    if not execute.hProcess:
        raise InstallerError(
            f"{package_name}: Windows opened the installer but did not provide a "
            "process handle; stopping to avoid starting the next package too early."
        )

    wait_for_single_object = kernel32.WaitForSingleObject
    wait_for_single_object.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait_for_single_object.restype = wintypes.DWORD
    get_exit_code = kernel32.GetExitCodeProcess
    get_exit_code.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    get_exit_code.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    try:
        wait_result = wait_for_single_object(execute.hProcess, 0xFFFFFFFF)
        if wait_result != 0:
            error = ctypes.get_last_error()
            raise InstallerError(
                f"{package_name}: could not wait for the installer process: "
                f"{ctypes.FormatError(error).strip()}"
            )
        exit_code = wintypes.DWORD()
        if not get_exit_code(execute.hProcess, ctypes.byref(exit_code)):
            error = ctypes.get_last_error()
            raise InstallerError(
                f"{package_name}: could not read the installer exit code: "
                f"{ctypes.FormatError(error).strip()}"
            )
        return int(exit_code.value)
    finally:
        close_handle(execute.hProcess)


def _validate_manual_exit_code(package: Package, exit_code: int) -> int:
    if exit_code not in {0, 1, 1641, 3010}:
        raise InstallerError(
            f"{package.name}: installer exited with code {exit_code}."
        )
    return exit_code


def launch_manual_package(
    package: Package,
    app_directory: Path,
    cache_directory: Path | None = None,
) -> int:
    if package.silent_supported:
        raise InstallerError(f"{package.name}: this package is configured for silent installation.")
    install_path_argument = _prepare_install_path_argument(package)
    installer_arguments = (
        [install_path_argument] if install_path_argument is not None else []
    )

    if package.download_url:
        if cache_directory is None:
            raise InstallerError(
                f"{package.name}: an online cache directory is required for manual installation."
            )
        installer_path = _download_installer(package, cache_directory)
    else:
        installer_path = (
            Path(package.offline_path)
            if package.offline_path
            else app_directory / "offline" / package.file_name
        )
        verify_file(installer_path, package.sha256, package.name)
    extension = installer_path.suffix.lower()
    if extension == ".msi":
        command = ["msiexec.exe", "/i", str(installer_path), *installer_arguments]
    elif extension == ".msp":
        command = ["msiexec.exe", "/p", str(installer_path), *installer_arguments]
    elif extension == ".msu":
        command = ["wusa.exe", str(installer_path), *installer_arguments]
    elif extension == ".exe":
        command = [str(installer_path), *installer_arguments]
    else:
        if installer_arguments:
            raise InstallerError(
                f"{package.name}: the associated-file launcher cannot pass an install-path argument."
            )
        exit_code = _launch_associated_file_and_wait(installer_path, package.name)
        return _validate_manual_exit_code(package, exit_code)

    try:
        process = subprocess.Popen(command, cwd=installer_path.parent, shell=False)
        exit_code = process.wait()
    except OSError as exc:
        raise InstallerError(
            f"{package.name}: could not launch the manual installer: {exc}"
        ) from exc
    return _validate_manual_exit_code(package, exit_code)
