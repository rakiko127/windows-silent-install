from __future__ import annotations

# Backward-compatible facade; feature logic lives in the services package.
import ctypes
import filecmp
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import winreg
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from ctypes import wintypes
from email.message import Message

from services.file_service import copy_offline_installer, md5_file, sha256_file, verify_file
from services.installed_apps import (
    find_installed_applications,
    list_installed_applications,
    uninstall_application,
)
from services.installation_service import (
    DEFAULT_INSTALL_ROOT,
    _ShellExecuteInfo,
    _download_installer,
    _launch_associated_file_and_wait,
    _prepare_install_path_argument,
    _validate_manual_exit_code,
    default_install_path,
    default_install_path_arg,
    install_package,
    launch_manual_package,
)
from services.models import InstalledApplication, InstallerDetection, InstallerError, Package
from services.package_catalog import (
    _software_name_from_file_name,
    _validate_target_compatibility,
    add_online_package,
    add_online_package_from_url,
    load_packages,
    register_offline_installer,
    remove_packages,
    update_package_settings,
)
from services.package_detection import _contains_binary_marker, _validate_file_name, detect_installer
