from __future__ import annotations

import ctypes
import platform
import re
import winreg
from ctypes import wintypes
from dataclasses import dataclass


class ComputerManagementError(Exception):
    """Raised when a Windows computer-name or domain operation fails."""


NETSETUP_UNJOINED = 1
NETSETUP_WORKGROUP_NAME = 2
NETSETUP_DOMAIN_NAME = 3
NETSETUP_JOIN_DOMAIN = 0x00000001
NETSETUP_ACCT_CREATE = 0x00000002
COMPUTER_NAME_PHYSICAL_DNS_HOSTNAME = 5


@dataclass(frozen=True)
class ComputerJoinStatus:
    name: str
    status: int

    @property
    def is_domain_joined(self) -> bool:
        return self.status == NETSETUP_DOMAIN_NAME

    @property
    def is_workgroup_joined(self) -> bool:
        return self.status == NETSETUP_WORKGROUP_NAME


def _format_windows_error(error_code: int) -> str:
    message = ctypes.FormatError(error_code).strip()
    return message or f"Windows error {error_code}"


def _require_administrator() -> None:
    try:
        is_administrator = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError) as exc:
        raise ComputerManagementError(
            f"Could not verify administrator privileges: {exc}"
        ) from exc
    if not is_administrator:
        raise ComputerManagementError(
            "Administrator privileges are required for computer and domain changes."
        )


def _load_netapi32():
    try:
        return ctypes.WinDLL("Netapi32", use_last_error=True)
    except OSError as exc:
        raise ComputerManagementError(
            f"Could not load the Windows domain-management API: {exc}"
        ) from exc


def get_computer_join_status() -> ComputerJoinStatus:
    netapi32 = _load_netapi32()
    try:
        get_join_information = netapi32.NetGetJoinInformation
    except AttributeError as exc:
        raise ComputerManagementError(
            "The Windows domain-status API is unavailable."
        ) from exc
    get_join_information.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_join_information.restype = wintypes.DWORD
    join_name = wintypes.LPWSTR()
    join_status = wintypes.DWORD()
    result = get_join_information(None, ctypes.byref(join_name), ctypes.byref(join_status))
    try:
        if result != 0:
            raise ComputerManagementError(
                f"Could not read the computer's domain status: "
                f"{_format_windows_error(result)}"
            )
        if join_status.value not in {
            NETSETUP_UNJOINED,
            NETSETUP_WORKGROUP_NAME,
            NETSETUP_DOMAIN_NAME,
        }:
            raise ComputerManagementError(
                f"Windows returned an unsupported domain status: {join_status.value}."
            )
        return ComputerJoinStatus(join_name.value or "", int(join_status.value))
    finally:
        if join_name:
            try:
                free_buffer = netapi32.NetApiBufferFree
            except AttributeError as exc:
                raise ComputerManagementError(
                    "The Windows domain-status buffer cleanup API is unavailable."
                ) from exc
            free_buffer.argtypes = [wintypes.LPVOID]
            free_buffer.restype = wintypes.DWORD
            free_result = free_buffer(ctypes.cast(join_name, wintypes.LPVOID))
            if free_result != 0:
                raise ComputerManagementError(
                    "Could not release the Windows domain-status buffer: "
                    f"{_format_windows_error(free_result)}"
                )


def _has_pending_computer_name_change() -> bool:
    computer_name_key = r"SYSTEM\CurrentControlSet\Control\ComputerName\ComputerName"
    active_name_key = (
        r"SYSTEM\CurrentControlSet\Control\ComputerName\ActiveComputerName"
    )
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, computer_name_key) as key:
            configured_name = winreg.QueryValueEx(key, "ComputerName")[0]
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, active_name_key) as key:
            active_name = winreg.QueryValueEx(key, "ComputerName")[0]
    except OSError as exc:
        raise ComputerManagementError(
            f"Could not verify whether a computer-name change is awaiting restart: {exc}"
        ) from exc
    if not isinstance(configured_name, str) or not isinstance(active_name, str):
        raise ComputerManagementError(
            "Windows returned invalid computer-name values from the registry."
        )
    return configured_name.casefold() != active_name.casefold()


def _validate_computer_name(computer_name: str) -> str:
    name = computer_name.strip()
    if (
        not name
        or len(name) > 15
        or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,13}[A-Za-z0-9])?", name)
        or name.isdecimal()
        or re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name, re.IGNORECASE)
    ):
        raise ComputerManagementError(
            "Computer name must be 1-15 ASCII letters, numbers, or hyphens; "
            "it cannot start/end with a hyphen or contain only numbers."
        )
    return name


def _validate_credentials(username: str, password: str) -> tuple[str | None, str | None]:
    account = username.strip()
    if "\x00" in account or "\x00" in password:
        raise ComputerManagementError("Credentials contain an invalid null character.")
    if bool(account) != bool(password):
        raise ComputerManagementError(
            "Enter both a domain account and password, or leave both blank to use "
            "the current Windows credentials."
        )
    return (account or None, password or None)


def _validate_domain_name(domain_name: str) -> str:
    domain = domain_name.strip()
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if len(domain) > 255 or not re.fullmatch(rf"{label}(?:\.{label})*", domain):
        raise ComputerManagementError(
            "Enter a valid AD domain name, such as corp.example or CONTOSO."
        )
    return domain


def _set_local_computer_name(computer_name: str) -> None:
    try:
        set_computer_name = ctypes.windll.kernel32.SetComputerNameExW
        set_computer_name.argtypes = [wintypes.DWORD, wintypes.LPCWSTR]
        set_computer_name.restype = wintypes.BOOL
        succeeded = set_computer_name(
            COMPUTER_NAME_PHYSICAL_DNS_HOSTNAME, computer_name
        )
        error_code = ctypes.get_last_error()
    except (AttributeError, OSError) as exc:
        raise ComputerManagementError(
            f"Windows could not change the computer name: {exc}"
        ) from exc
    if not succeeded:
        raise ComputerManagementError(
            f"Windows could not change the computer name: "
            f"{_format_windows_error(error_code)}"
        )


def _rename_domain_member(
    computer_name: str, username: str | None, password: str | None
) -> None:
    netapi32 = _load_netapi32()
    try:
        rename_machine = netapi32.NetRenameMachineInDomain
    except AttributeError as exc:
        raise ComputerManagementError(
            "The Windows domain-rename API is unavailable."
        ) from exc
    rename_machine.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    ]
    rename_machine.restype = wintypes.DWORD
    result = rename_machine(None, computer_name, username, password, 0)
    if result != 0:
        raise ComputerManagementError(
            f"Could not rename the domain computer: {_format_windows_error(result)}"
        )


def rename_computer(
    computer_name: str, username: str = "", password: str = ""
) -> bool:
    name = _validate_computer_name(computer_name)
    account, secret = _validate_credentials(username, password)
    _require_administrator()
    current_name = platform.node().split(".", 1)[0]
    if name.casefold() == current_name.casefold():
        return False

    join_status = get_computer_join_status()
    if _has_pending_computer_name_change():
        raise ComputerManagementError(
            "A computer-name change is already waiting for restart. Restart Windows "
            "before requesting another name change."
        )
    if join_status.is_domain_joined:
        _rename_domain_member(name, account, secret)
    else:
        _set_local_computer_name(name)
    return True


def _join_domain(domain_name: str, username: str | None, password: str | None) -> None:
    netapi32 = _load_netapi32()
    try:
        join_domain = netapi32.NetJoinDomain
    except AttributeError as exc:
        raise ComputerManagementError(
            "The Windows domain-join API is unavailable."
        ) from exc
    join_domain.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    ]
    join_domain.restype = wintypes.DWORD
    options = NETSETUP_JOIN_DOMAIN | NETSETUP_ACCT_CREATE
    result = join_domain(None, domain_name, None, username, password, options)
    if result != 0:
        raise ComputerManagementError(
            f"Could not join the AD domain: {_format_windows_error(result)}"
        )


def join_ad_domain(
    domain_name: str, username: str = "", password: str = ""
) -> None:
    domain = _validate_domain_name(domain_name)
    account, secret = _validate_credentials(username, password)
    _require_administrator()

    join_status = get_computer_join_status()
    if join_status.is_domain_joined:
        raise ComputerManagementError(
            f"This computer is already joined to the AD domain '{join_status.name}'."
        )
    if _has_pending_computer_name_change():
        raise ComputerManagementError(
            "A computer-name change is waiting for restart. Restart Windows before "
            "joining the AD domain so the correct computer name is used."
        )
    _join_domain(domain, account, secret)
