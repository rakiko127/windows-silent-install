import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from subprocess import CompletedProcess

from installer import (
    InstallerError,
    Package,
    _download_installer,
    add_online_package,
    add_online_package_from_url,
    copy_offline_installer,
    default_install_path,
    default_install_path_arg,
    detect_installer,
    find_installed_applications,
    install_package,
    launch_manual_package,
    load_packages,
    md5_file,
    register_offline_installer,
    remove_packages,
    update_package_settings,
)


class InstallerTests(unittest.TestCase):
    def test_loads_configured_package_and_argument_array(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "https://example.com/setup.exe",
                                "sha256": "a" * 64,
                                "silentArgs": ["/S", "/norestart"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            [package] = load_packages(manifest_path)

            self.assertEqual(package.silent_args, ("/S", "/norestart"))
            self.assertEqual(package.target_os, "未标注")
            self.assertEqual(package.target_architecture, "未标注")

    def test_loads_online_package_without_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "https://example.com/setup.exe",
                                "sha256": "",
                                "silentArgs": [],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            [package] = load_packages(manifest_path)

            self.assertEqual(package.sha256, "")

    def test_ignores_legacy_sha256_for_online_package(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "https://example.com/setup.exe",
                                "sha256": "0" * 64,
                                "silentArgs": [],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            [package] = load_packages(manifest_path)

            self.assertEqual(package.sha256, "")

    def test_online_install_does_not_require_or_persist_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "https://example.com/setup.exe",
                                "sha256": "",
                                "silentArgs": ["/S"],
                                "silentSupported": True,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            package = load_packages(manifest_path)[0]
            installer_bytes = b"MZ" + b"\x00" * 24
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.geturl.return_value = package.download_url
            response.read.side_effect = [installer_bytes, b""]

            with (
                patch("installer.urllib.request.urlopen", return_value=response),
                patch(
                    "installer.subprocess.run",
                    return_value=CompletedProcess(args=[], returncode=0),
                ) as run_installer,
            ):
                result = install_package(package, "online", root, root / "cache")

            saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(result, 0)
            self.assertEqual(saved_manifest["packages"][0]["sha256"], "")
            self.assertTrue((root / "cache" / package.file_name).is_file())
            run_installer.assert_called_once()

    def test_online_download_ignores_configured_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            installer_bytes = b"MZ" + b"\x00" * 24
            package = Package(
                id="sample",
                name="Sample",
                enabled=True,
                file_name="setup.exe",
                download_url="https://example.com/setup.exe",
                sha256="0" * 64,
                silent_args=("/S",),
                silent_supported=True,
            )
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.geturl.return_value = package.download_url
            response.read.side_effect = [installer_bytes, b""]

            with patch("installer.urllib.request.urlopen", return_value=response):
                cached_installer = _download_installer(package, root / "cache")

            self.assertEqual(cached_installer.read_bytes(), installer_bytes)

    def test_editing_online_package_clears_legacy_hash_policy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "https://example.com/setup.exe",
                                "sha256": "b" * 64,
                                "trustOnFirstUse": True,
                                "silentArgs": [],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            update_package_settings(
                manifest_path,
                "sample",
                download_url="https://example.com/setup.exe",
                sha256="",
                silent_args=(),
                install_path="",
                install_path_arg="",
            )
            [package] = load_packages(manifest_path)
            self.assertEqual(package.sha256, "")
            saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertNotIn("trustOnFirstUse", saved_manifest["packages"][0])

    def test_online_download_rejects_html_without_sha256_requirement(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "https://example.com/setup.exe",
                                "sha256": "",
                                "silentArgs": [],
                                "silentSupported": True,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            package = load_packages(manifest_path)[0]
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.geturl.return_value = package.download_url
            response.read.side_effect = [b"<html>verification page</html>", b""]

            with (
                patch("installer.urllib.request.urlopen", return_value=response),
                patch("installer.subprocess.run") as run_installer,
            ):
                with self.assertRaisesRegex(InstallerError, "valid supported installer"):
                    install_package(
                        package,
                        "online",
                        root,
                        root / "cache",
                    )

            run_installer.assert_not_called()
            saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_manifest["packages"][0]["sha256"], "")
            self.assertFalse((root / "cache" / package.file_name).exists())

    def test_detects_installed_application_and_version_from_registry(self) -> None:
        class FakeKey:
            def __init__(self, path: str) -> None:
                self.path = path

            def __enter__(self) -> "FakeKey":
                return self

            def __exit__(self, *_args: object) -> None:
                _ = _args
                return None

        uninstall_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        registry_values = {
            "7zip": {
                "DisplayName": "7-Zip 26.06 (x64 edition)",
                "DisplayVersion": "26.06",
                "InstallLocation": r"C:\Program Files\7-Zip",
                "Publisher": "7-Zip",
                "UninstallString": '"C:\\Program Files\\7-Zip\\Uninstall.exe"',
                "QuietUninstallString": "",
                "SystemComponent": 0,
            }
        }

        def open_key(root: object, subkey: object, *_args: object) -> FakeKey:
            _ = _args
            if isinstance(root, FakeKey):
                return FakeKey(f"{root.path}\\{subkey}")
            return FakeKey(str(subkey))

        def enum_key(key: FakeKey, index: int) -> str:
            if key.path == uninstall_path and index == 0:
                return "7zip"
            raise OSError("no more registry entries")

        def query_value(key: FakeKey, name: str) -> tuple[str, int]:
            value = registry_values[key.path.rsplit("\\", 1)[-1]][name]
            return value, 1

        package = Package(
            id="sevenzip",
            name="7-Zip",
            enabled=True,
            file_name="7z.exe",
            download_url="",
            sha256="a" * 64,
            silent_args=("/S",),
            detection_name="7-Zip",
        )
        with (
            patch("installer.winreg.OpenKey", side_effect=open_key),
            patch("installer.winreg.EnumKey", side_effect=enum_key),
            patch("installer.winreg.QueryValueEx", side_effect=query_value),
        ):
            detected = find_installed_applications([package])

        self.assertEqual(detected["sevenzip"].version, "26.06")
        self.assertEqual(
            detected["sevenzip"].install_location,
            r"C:\Program Files\7-Zip",
        )

    def test_rejects_file_name_that_escapes_offline_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "..\\outside.exe",
                                "downloadUrl": "",
                                "sha256": "a" * 64,
                                "silentArgs": ["/S"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(InstallerError, "plain file name"):
                load_packages(manifest_path)

    def test_hash_mismatch_blocks_installer_execution(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            app_directory = Path(temporary_directory)
            offline_directory = app_directory / "offline"
            offline_directory.mkdir()
            installer_path = offline_directory / "setup.exe"
            installer_path.write_bytes(b"not the expected installer")

            package = Package(
                id="sample",
                name="Sample",
                enabled=True,
                file_name="setup.exe",
                download_url="",
                sha256="0" * 64,
                silent_args=("/S",),
            )
            with patch("installer.subprocess.run") as run_installer:
                with self.assertRaisesRegex(InstallerError, "SHA-256 mismatch"):
                    install_package(package, "offline", app_directory, app_directory / "cache")
            run_installer.assert_not_called()

    def test_offline_install_runs_verified_installer_without_shell(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            app_directory = Path(temporary_directory)
            offline_directory = app_directory / "offline"
            offline_directory.mkdir()
            installer_path = offline_directory / "setup.exe"
            installer_path.write_bytes(b"trusted installer fixture")
            expected_hash = hashlib.sha256(installer_path.read_bytes()).hexdigest()

            manifest_path = app_directory / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "",
                                "sha256": expected_hash,
                                "silentArgs": ["/S", "/quiet"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            [package] = load_packages(manifest_path)

            with patch(
                "installer.subprocess.run",
                return_value=CompletedProcess(args=[], returncode=0),
            ) as run_installer:
                result = install_package(package, "offline", app_directory, app_directory / "cache")

            self.assertEqual(result, 0)
            self.assertEqual(
                run_installer.call_args.args[0],
                [str(installer_path), "/S", "/quiet"],
            )
            self.assertFalse(run_installer.call_args.kwargs["shell"])

    def test_detects_7zip_silent_switch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            installer_path = Path(temporary_directory) / "7z2606-x64.exe"
            installer_path.write_bytes(b"MZ" + b"\x00" * 20 + b"7-Zip")

            detection = detect_installer(installer_path)

            self.assertTrue(detection.silent_supported)
            self.assertEqual(detection.installer_type, "7-Zip EXE")
            self.assertEqual(detection.silent_args, ("/S",))

    def test_unknown_exe_is_classified_as_not_silently_supported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            installer_path = Path(temporary_directory) / "unknown.exe"
            installer_path.write_bytes(b"MZ" + b"\x00" * 32)

            detection = detect_installer(installer_path)

            self.assertFalse(detection.silent_supported)
            self.assertEqual(detection.installer_type, "Unrecognized EXE")
            self.assertEqual(detection.silent_args, ())

    def test_selecting_offline_installer_saves_original_path_without_copying(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_directory = root / "other-folder"
            source_directory.mkdir()
            source = source_directory / "mystery.exe"
            source.write_bytes(b"MZ" + b"\x00" * 32)
            manifest_path = root / "software-manifest.json"
            manifest_path.write_text('{"packages": []}', encoding="utf-8")

            selected = register_offline_installer(
                source,
                manifest_path,
                target_os="Windows 10/11",
                target_architecture="x64",
            )
            [saved_package] = load_packages(manifest_path)

            self.assertFalse(selected.silent_supported)
            self.assertFalse(saved_package.silent_supported)
            self.assertEqual(saved_package.target_os, "Windows 10/11")
            self.assertEqual(saved_package.target_architecture, "x64")
            self.assertEqual(saved_package.offline_path, str(source.resolve()))
            self.assertTrue(source.is_file())
            self.assertFalse((root / "offline").exists())
            self.assertEqual(saved_package.file_name, "mystery.exe")
            self.assertEqual(saved_package.detection_name, "mystery")

    def test_reselecting_offline_installer_updates_compatibility_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "sample.msi"
            source.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 24)
            manifest_path = root / "software-manifest.json"
            manifest_path.write_text('{"packages": []}', encoding="utf-8")
            register_offline_installer(
                source,
                manifest_path,
                target_os="Windows 10",
                target_architecture="x64",
            )

            updated = register_offline_installer(
                source,
                manifest_path,
                target_os="Windows 11",
                target_architecture="ARM64",
            )

            self.assertEqual(updated.target_os, "Windows 11")
            self.assertEqual(updated.target_architecture, "ARM64")
            self.assertEqual(len(load_packages(manifest_path)), 1)

    def test_copying_offline_installer_preserves_source_and_uses_destination_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_directory = root / "outside"
            source_directory.mkdir()
            source = source_directory / "setup.exe"
            source.write_bytes(b"installer contents")
            offline_directory = root / "offline"

            copied = copy_offline_installer(source, offline_directory)

            self.assertEqual(copied, (offline_directory / "setup.exe").resolve())
            self.assertEqual(copied.read_bytes(), source.read_bytes())
            self.assertTrue(source.is_file())

    def test_copying_offline_installer_does_not_overwrite_different_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            first_source = root / "first" / "setup.exe"
            second_source = root / "second" / "setup.exe"
            first_source.parent.mkdir()
            second_source.parent.mkdir()
            first_source.write_bytes(b"first installer")
            second_source.write_bytes(b"second installer")
            offline_directory = root / "offline"

            first_copy = copy_offline_installer(first_source, offline_directory)
            second_copy = copy_offline_installer(second_source, offline_directory)

            self.assertEqual(first_copy.name, "setup.exe")
            self.assertEqual(second_copy.name, "setup (2).exe")
            self.assertEqual(first_copy.read_bytes(), b"first installer")
            self.assertEqual(second_copy.read_bytes(), b"second installer")

    def test_manual_installer_starts_verified_original_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "manual-setup.exe"
            source.write_bytes(b"manual installer fixture")
            package = Package(
                id="manual",
                name="Manual installer",
                enabled=True,
                file_name=source.name,
                download_url="",
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                silent_args=(),
                silent_supported=False,
                offline_path=str(source),
            )

            process = Mock()
            process.wait.return_value = 0
            with patch("installer.subprocess.Popen", return_value=process) as launch:
                exit_code = launch_manual_package(package, root)

            launch.assert_called_once_with(
                [str(source)], cwd=root, shell=False
            )
            process.wait.assert_called_once_with()
            self.assertEqual(exit_code, 0)

    def test_online_package_without_silent_support_launches_cached_installer(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            cache_directory = root / "cache"
            cache_directory.mkdir()
            source = cache_directory / "manual-setup.exe"
            source.write_bytes(b"MZ" + b"\x00" * 24)
            package = Package(
                id="manual",
                name="Manual online installer",
                enabled=True,
                file_name=source.name,
                download_url="https://example.com/manual-setup.exe",
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                silent_args=(),
                silent_supported=False,
            )
            process = Mock()
            process.wait.return_value = 0

            with (
                patch("installer.subprocess.Popen", return_value=process) as launch,
                patch("installer.urllib.request.urlopen") as download,
            ):
                exit_code = launch_manual_package(package, root, cache_directory)

            launch.assert_called_once_with(
                [str(source)], cwd=cache_directory, shell=False
            )
            process.wait.assert_called_once_with()
            download.assert_not_called()
            self.assertEqual(exit_code, 0)

    def test_manual_installer_reports_failure_after_waiting_for_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "manual-setup.exe"
            source.write_bytes(b"manual installer fixture")
            package = Package(
                id="manual",
                name="Manual installer",
                enabled=True,
                file_name=source.name,
                download_url="",
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                silent_args=(),
                silent_supported=False,
                offline_path=str(source),
            )
            process = Mock()
            process.wait.return_value = 1602

            with patch("installer.subprocess.Popen", return_value=process):
                with self.assertRaisesRegex(InstallerError, "exited with code 1602"):
                    launch_manual_package(package, root)
            process.wait.assert_called_once_with()

    def test_manual_installer_allows_vendor_specific_exit_code_one(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "manual-setup.exe"
            source.write_bytes(b"manual installer fixture")
            package = Package(
                id="manual",
                name="Manual installer",
                enabled=True,
                file_name=source.name,
                download_url="",
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                silent_args=(),
                silent_supported=False,
                offline_path=str(source),
            )
            process = Mock()
            process.wait.return_value = 1

            with patch("installer.subprocess.Popen", return_value=process):
                exit_code = launch_manual_package(package, root)

            self.assertEqual(exit_code, 1)
            process.wait.assert_called_once_with()

    def test_associated_manual_installer_waits_for_windows_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "manual.msix"
            source.write_bytes(b"manual package fixture")
            package = Package(
                id="manual",
                name="Manual package",
                enabled=True,
                file_name=source.name,
                download_url="",
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                silent_args=(),
                silent_supported=False,
                offline_path=str(source),
            )
            shell32 = Mock()
            kernel32 = Mock()

            def start_shell_file(pointer: object) -> bool:
                pointer._obj.hProcess = 1234
                return True

            def get_exit_code(handle: int, output: object) -> bool:
                self.assertEqual(handle, 1234)
                output._obj.value = 0
                return True

            shell32.ShellExecuteExW.side_effect = start_shell_file
            kernel32.WaitForSingleObject.return_value = 0
            kernel32.GetExitCodeProcess.side_effect = get_exit_code

            with patch(
                "installer.ctypes.WinDLL",
                side_effect=[shell32, kernel32],
            ):
                exit_code = launch_manual_package(package, root)

            self.assertEqual(exit_code, 0)
            kernel32.WaitForSingleObject.assert_called_once()
            kernel32.CloseHandle.assert_called_once_with(1234)

    def test_add_online_package_saves_configured_parameters(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "software-manifest.json"
            manifest_path.write_text('{"packages": []}', encoding="utf-8")

            package = add_online_package(
                manifest_path,
                package_id="sample",
                name="Sample",
                file_name="sample.exe",
                download_url="https://example.com/sample.exe",
                installer_type="EXE",
                silent_supported=True,
                silent_args=("/S",),
                target_os="Windows 11",
                target_architecture="ARM64",
                detection_name="Sample Product",
            )

            self.assertEqual(package.id, "sample")
            self.assertEqual(package.sha256, "")
            self.assertEqual(package.silent_args, ("/S",))
            self.assertEqual(package.target_os, "Windows 11")
            self.assertEqual(package.target_architecture, "ARM64")
            self.assertEqual(package.detection_name, "Sample Product")

    def test_removes_only_selected_packages_from_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {"id": "keep", "name": "Keep"},
                            {"id": "remove", "name": "Remove"},
                        ]
                    }
                ),
                encoding="utf-8",
            )

            removed_names = remove_packages(manifest_path, {"remove"})

            self.assertEqual(removed_names, ["Remove"])
            remaining = json.loads(manifest_path.read_text(encoding="utf-8"))["packages"]
            self.assertEqual([item["id"] for item in remaining], ["keep"])

    def test_add_online_package_rejects_non_https_url(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "software-manifest.json"
            manifest_path.write_text('{"packages": []}', encoding="utf-8")

            with self.assertRaisesRegex(InstallerError, "HTTPS"):
                add_online_package(
                    manifest_path,
                    package_id="sample",
                    name="Sample",
                    file_name="sample.exe",
                    download_url="http://example.com/sample.exe",
                    sha256="a" * 64,
                    installer_type="EXE",
                    silent_supported=True,
                    silent_args=("/S",),
                )

    def test_online_url_import_downloads_and_detects_installer_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            manifest_path = root / "software-manifest.json"
            manifest_path.write_text('{"packages": []}', encoding="utf-8")
            cache_directory = root / "cache"
            installer_bytes = b"MZ" + b"\x00" * 24 + b"Nullsoft Install System"
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.geturl.return_value = (
                "https://downloads.example.com/SampleSetup.exe"
            )
            response.headers = {
                "Content-Disposition": 'attachment; filename="SampleSetup.exe"'
            }
            response.read.side_effect = [installer_bytes, b""]

            with patch("installer.urllib.request.urlopen", return_value=response):
                package = add_online_package_from_url(
                    manifest_path,
                    cache_directory,
                    "https://downloads.example.com/latest",
                    target_os="Windows 10/11",
                    target_architecture="x64",
                )

            self.assertEqual(package.name, "Sample")
            self.assertEqual(package.file_name, "SampleSetup.exe")
            self.assertEqual(package.installer_type, "NSIS EXE")
            self.assertTrue(package.silent_supported)
            self.assertEqual(package.silent_args, ("/S",))
            self.assertEqual(package.target_os, "Windows 10/11")
            self.assertEqual(package.target_architecture, "x64")
            self.assertEqual(package.sha256, "")
            self.assertTrue((cache_directory / package.file_name).is_file())
            with (
                patch("installer.urllib.request.urlopen") as download,
                patch(
                    "installer.subprocess.run",
                    return_value=CompletedProcess(args=[], returncode=0),
                ),
            ):
                install_package(
                    package,
                    "online",
                    root,
                    cache_directory,
                )
            download.assert_not_called()

    def test_selecting_msi_recognizes_silent_installation_without_copying(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_directory = root / "current-packages"
            source_directory.mkdir()
            source = source_directory / "sample.msi"
            source.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 24)
            manifest_path = root / "software-manifest.json"
            manifest_path.write_text('{"packages": []}', encoding="utf-8")

            selected = register_offline_installer(source, manifest_path)

            self.assertTrue(selected.silent_supported)
            self.assertEqual(selected.installer_type, "MSI")
            self.assertEqual(selected.silent_args, ("/qn", "/norestart"))
            self.assertEqual(selected.offline_path, str(source.resolve()))
            self.assertFalse((root / "offline").exists())

    def test_existing_offline_installer_can_be_associated_with_installed_app(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "installer.exe"
            source.write_bytes(b"MZ" + b"\x00" * 24)
            manifest_path = root / "software-manifest.json"
            manifest_path.write_text('{"packages": []}', encoding="utf-8")
            initially_registered = register_offline_installer(
                source, manifest_path
            )

            registered = register_offline_installer(
                source,
                manifest_path,
                detection_name="Installed Product",
            )

            self.assertEqual(registered.id, initially_registered.id)
            self.assertEqual(registered.detection_name, "Installed Product")
            self.assertEqual(len(load_packages(manifest_path)), 1)

    def test_offline_install_uses_selected_original_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_directory = root / "current-packages"
            source_directory.mkdir()
            installer_path = source_directory / "setup.exe"
            installer_path.write_bytes(b"selected package fixture")
            package = Package(
                id="selected",
                name="Selected",
                enabled=True,
                file_name=installer_path.name,
                download_url="",
                sha256=hashlib.sha256(installer_path.read_bytes()).hexdigest(),
                silent_args=("/S",),
                offline_path=str(installer_path),
            )

            with patch(
                "installer.subprocess.run",
                return_value=CompletedProcess(args=[], returncode=0),
            ) as run_installer:
                install_package(package, "offline", root, root / "cache")

            self.assertEqual(run_installer.call_args.args[0][0], str(installer_path))

    def test_md5_metadata_hash_matches_file_contents(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            file_path = Path(temporary_directory) / "package.msi"
            file_path.write_bytes(b"installer metadata")

            self.assertEqual(
                md5_file(file_path),
                hashlib.md5(b"installer metadata", usedforsecurity=False).hexdigest(),
            )

    def test_msi_uses_msiexec_for_silent_install(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            offline_directory = root / "offline"
            offline_directory.mkdir()
            installer_path = offline_directory / "sample.msi"
            installer_path.write_bytes(b"trusted MSI fixture")
            package = Package(
                id="sample",
                name="Sample MSI",
                enabled=True,
                file_name=installer_path.name,
                download_url="",
                sha256=hashlib.sha256(installer_path.read_bytes()).hexdigest(),
                silent_args=("/qn", "/norestart"),
                installer_type="MSI",
            )

            with patch(
                "installer.subprocess.run",
                return_value=CompletedProcess(args=[], returncode=0),
            ) as run_installer:
                install_package(package, "offline", root, root / "cache")

            self.assertEqual(
                run_installer.call_args.args[0],
                ["msiexec.exe", "/i", str(installer_path), "/qn", "/norestart"],
            )

    def test_unsupported_installer_is_never_executed(self) -> None:
        package = Package(
            id="unknown",
            name="Unknown installer",
            enabled=True,
            file_name="unknown.exe",
            download_url="",
            sha256="0" * 64,
            silent_args=(),
            silent_supported=False,
        )

        with patch("installer.subprocess.run") as run_installer:
            with self.assertRaisesRegex(InstallerError, "not supported"):
                install_package(package, "offline", Path("."), Path("cache"))

        run_installer.assert_not_called()

    def test_saves_online_parameters_and_install_path_template(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "packages": [
                            {
                                "id": "sample",
                                "name": "Sample",
                                "enabled": True,
                                "fileName": "setup.exe",
                                "downloadUrl": "",
                                "sha256": "a" * 64,
                                "silentArgs": ["/S"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            update_package_settings(
                manifest_path,
                "sample",
                download_url="https://example.com/setup.exe",
                sha256="B" * 64,
                silent_args=("/S", "/quiet"),
                install_path="C:\\Apps\\Sample",
                install_path_arg='/D="{path}"',
                target_os="Windows 11",
                target_architecture="x64",
                detection_name="Sample Product",
            )
            [package] = load_packages(manifest_path)

            self.assertEqual(package.download_url, "https://example.com/setup.exe")
            self.assertEqual(package.sha256, "")
            self.assertEqual(package.silent_args, ("/S", "/quiet"))
            self.assertEqual(package.install_path, "C:\\Apps\\Sample")
            self.assertEqual(package.install_path_arg, '/D="{path}"')
            self.assertEqual(package.target_os, "Windows 11")
            self.assertEqual(package.target_architecture, "x64")
            self.assertEqual(package.detection_name, "Sample Product")

    def test_install_path_is_passed_using_the_configured_template(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            offline_directory = root / "offline"
            offline_directory.mkdir()
            install_parent = root / "Program Files"
            install_parent.mkdir()
            install_path = install_parent / "Sample"
            installer_path = offline_directory / "setup.exe"
            installer_path.write_bytes(b"trusted installer fixture")
            package = Package(
                id="sample",
                name="Sample",
                enabled=True,
                file_name=installer_path.name,
                download_url="",
                sha256=hashlib.sha256(installer_path.read_bytes()).hexdigest(),
                silent_args=("/S",),
                install_path=str(install_path),
                install_path_arg='/D="{path}"',
            )

            with patch(
                "installer.subprocess.run",
                return_value=CompletedProcess(args=[], returncode=0),
            ) as run_installer:
                install_package(package, "offline", root, root / "cache")

            self.assertEqual(
                run_installer.call_args.args[0],
                [
                    str(installer_path),
                    "/S",
                    f'/D="{install_path}"',
                ],
            )
            self.assertTrue(install_path.is_dir())

    def test_nsis_default_install_path_argument_handles_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            installer_path = root / "sample.exe"
            installer_path.write_bytes(b"trusted NSIS installer fixture")
            install_parent = root / "Program Files"
            install_parent.mkdir()
            install_path = install_parent / "Sample App"
            package = Package(
                id="sample",
                name="Sample App",
                enabled=True,
                file_name=installer_path.name,
                download_url="",
                sha256=hashlib.sha256(installer_path.read_bytes()).hexdigest(),
                silent_args=("/S",),
                installer_type="NSIS EXE",
                install_path=str(install_path),
                offline_path=str(installer_path),
            )

            with patch(
                "installer.subprocess.run",
                return_value=CompletedProcess(args=[], returncode=0),
            ) as run_installer:
                install_package(package, "offline", root, root / "cache")

            self.assertEqual(
                run_installer.call_args.args[0][-1],
                f"/D={install_path}",
            )

    def test_default_7zip_install_path_uses_7z_folder(self) -> None:
        package = Package(
            id="7zip-x64",
            name="7-Zip 26.06 (64 位)",
            enabled=True,
            file_name="7z2606-x64.exe",
            download_url="https://example.com/7z.exe",
            sha256="a" * 64,
            silent_args=("/S",),
            installer_type="7-Zip EXE",
        )

        self.assertEqual(default_install_path(package), Path(r"D:\Program Files\7z"))

    def test_defaults_install_path_argument_for_known_exe_installers(self) -> None:
        for installer_type, expected in (
            ("7-Zip EXE", '/D="{path}"'),
            ("NSIS EXE", "/D={path}"),
            ("Inno Setup EXE", '/DIR="{path}"'),
            ("MSI", ""),
        ):
            with self.subTest(installer_type=installer_type):
                package = Package(
                    id="sample",
                    name="Sample",
                    enabled=True,
                    file_name="sample.exe",
                    download_url="",
                    sha256="a" * 64,
                    silent_args=("/S",),
                    installer_type=installer_type,
                )

                self.assertEqual(default_install_path_arg(package), expected)

    def test_missing_install_parent_reports_invalid_path_without_launching(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            installer_path = root / "setup.exe"
            installer_path.write_bytes(b"trusted installer fixture")
            package = Package(
                id="sample",
                name="Sample",
                enabled=True,
                file_name=installer_path.name,
                download_url="",
                sha256=hashlib.sha256(installer_path.read_bytes()).hexdigest(),
                silent_args=("/S",),
                install_path=str(root / "missing-parent" / "Sample"),
                install_path_arg='/DIR="{path}"',
            )

            with patch("installer.subprocess.run") as run_installer:
                with self.assertRaisesRegex(InstallerError, "当前文件路径设置错误"):
                    install_package(package, "offline", root, root / "cache")

            run_installer.assert_not_called()
            self.assertFalse((root / "missing-parent").exists())

    def test_manual_installer_receives_configured_install_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            install_parent = root / "Program Files"
            install_parent.mkdir()
            install_path = install_parent / "Sample"
            installer_path = root / "setup.exe"
            installer_path.write_bytes(b"trusted installer fixture")
            package = Package(
                id="sample",
                name="Sample",
                enabled=True,
                file_name=installer_path.name,
                download_url="",
                sha256=hashlib.sha256(installer_path.read_bytes()).hexdigest(),
                silent_args=(),
                silent_supported=False,
                install_path=str(install_path),
                install_path_arg='/DIR="{path}"',
                offline_path=str(installer_path),
            )
            process = Mock()
            process.wait.return_value = 0

            with patch("installer.subprocess.Popen", return_value=process) as launch:
                launch_manual_package(package, root)

            self.assertEqual(
                launch.call_args.args[0],
                [str(installer_path), f'/DIR="{install_path}"'],
            )
            self.assertTrue(install_path.is_dir())

    def test_rejects_install_path_without_an_installer_template(self) -> None:
        package = Package(
            id="sample",
            name="Sample",
            enabled=True,
            file_name="setup.exe",
            download_url="",
            sha256="0" * 64,
            silent_args=("/S",),
            install_path="C:\\Apps\\Sample",
        )

        with patch("installer.subprocess.run") as run_installer:
            with self.assertRaisesRegex(InstallerError, "no installPathArg template"):
                install_package(package, "offline", Path("."), Path("cache"))

        run_installer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
