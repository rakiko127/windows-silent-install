import unittest
from unittest.mock import Mock, patch

from services.installed_apps import (
    UNINSTALL_REGISTRY_PATH,
    find_installed_applications,
    list_installed_applications,
    uninstall_application,
)
from services.models import InstalledApplication, InstallerError, Package


class InstalledAppsTests(unittest.TestCase):
    def test_lists_registry_apps_with_publisher_and_uninstall_commands(self) -> None:
        class FakeKey:
            def __init__(self, path: str) -> None:
                self.path = path

            def __enter__(self) -> "FakeKey":
                return self

            def __exit__(self, *_args: object) -> None:
                _ = _args
                return None

        values = {
            "DisplayName": "Sample App",
            "DisplayVersion": "2.4",
            "InstallLocation": r"C:\Apps\Sample",
            "Publisher": "Example Publisher",
            "UninstallString": '"C:\\Apps\\Sample\\uninstall.exe" /remove',
            "QuietUninstallString": '"C:\\Apps\\Sample\\uninstall.exe" /silent',
            "SystemComponent": 0,
        }

        def open_key(root: object, subkey: object, *_args: object) -> FakeKey:
            _ = _args
            if isinstance(root, FakeKey):
                return FakeKey(f"{root.path}\\{subkey}")
            return FakeKey(str(subkey))

        def enum_key(key: FakeKey, index: int) -> str:
            if key.path == UNINSTALL_REGISTRY_PATH and index == 0:
                return "sample"
            raise OSError("no more registry entries")

        def query_value(key: FakeKey, name: str) -> tuple[object, int]:
            _ = key
            if name not in values:
                raise FileNotFoundError(name)
            return values[name], 1

        with (
            patch("services.installed_apps.winreg.OpenKey", side_effect=open_key),
            patch("services.installed_apps.winreg.EnumKey", side_effect=enum_key),
            patch(
                "services.installed_apps.winreg.QueryValueEx",
                side_effect=query_value,
            ),
        ):
            applications = list_installed_applications()

        self.assertEqual(len(applications), 1)
        application = applications[0]
        self.assertEqual(application.display_name, "Sample App")
        self.assertEqual(application.version, "2.4")
        self.assertEqual(application.publisher, "Example Publisher")
        self.assertEqual(
            application.uninstall_string,
            '"C:\\Apps\\Sample\\uninstall.exe" /remove',
        )
        self.assertEqual(
            application.quiet_uninstall_string,
            '"C:\\Apps\\Sample\\uninstall.exe" /silent',
        )

    def test_matching_package_uses_enriched_registry_entry(self) -> None:
        class FakeKey:
            def __init__(self, path: str) -> None:
                self.path = path

            def __enter__(self) -> "FakeKey":
                return self

            def __exit__(self, *_args: object) -> None:
                _ = _args
                return None

        values = {
            "DisplayName": "Sample App",
            "DisplayVersion": "2.4",
            "InstallLocation": r"C:\Apps\Sample",
            "Publisher": "Example Publisher",
            "UninstallString": "uninstall.exe /remove",
            "SystemComponent": 0,
        }

        def open_key(root: object, subkey: object, *_args: object) -> FakeKey:
            _ = _args
            if isinstance(root, FakeKey):
                return FakeKey(f"{root.path}\\{subkey}")
            return FakeKey(str(subkey))

        def enum_key(key: FakeKey, index: int) -> str:
            if key.path == UNINSTALL_REGISTRY_PATH and index == 0:
                return "sample"
            raise OSError("no more registry entries")

        def query_value(key: FakeKey, name: str) -> tuple[object, int]:
            _ = key
            if name not in values:
                raise FileNotFoundError(name)
            return values[name], 1

        package = Package(
            id="sample",
            name="Sample App",
            enabled=True,
            file_name="sample.exe",
            download_url="",
            sha256="a" * 64,
            silent_args=("/S",),
        )
        with (
            patch("services.installed_apps.winreg.OpenKey", side_effect=open_key),
            patch("services.installed_apps.winreg.EnumKey", side_effect=enum_key),
            patch(
                "services.installed_apps.winreg.QueryValueEx",
                side_effect=query_value,
            ),
        ):
            installed = find_installed_applications([package])

        self.assertEqual(installed["sample"].publisher, "Example Publisher")
        self.assertEqual(installed["sample"].uninstall_string, "uninstall.exe /remove")

    def test_uninstall_runs_registered_command_without_shell(self) -> None:
        application = InstalledApplication(
            display_name="Sample App",
            version="2.4",
            install_location="",
            registry_architecture="64 位注册表",
            uninstall_string='"C:\\Apps\\Sample\\uninstall.exe" /remove',
        )
        process = Mock()
        process.wait.return_value = 0

        with patch(
            "services.installed_apps.subprocess.Popen",
            return_value=process,
        ) as launch:
            result = uninstall_application(application)

        launch.assert_called_once_with(application.uninstall_string, shell=False)
        process.wait.assert_called_once_with()
        self.assertEqual(result, 0)

    def test_msi_uninstall_uses_product_code_and_uninstall_action(self) -> None:
        product_code = "{01234567-89AB-CDEF-0123-456789ABCDEF}"
        application = InstalledApplication(
            display_name="Sample MSI",
            version="1.0",
            install_location="",
            registry_architecture="64 位注册表",
            uninstall_string=f"MsiExec.exe /I{product_code}",
        )
        process = Mock()
        process.wait.return_value = 3010

        with patch(
            "services.installed_apps.subprocess.Popen",
            return_value=process,
        ) as launch:
            result = uninstall_application(application)

        launch.assert_called_once_with(
            ["msiexec.exe", "/x", product_code],
            shell=False,
        )
        self.assertEqual(result, 3010)

    def test_uninstall_without_registered_command_fails_explicitly(self) -> None:
        application = InstalledApplication(
            display_name="Portable App",
            version="1.0",
            install_location=r"C:\Apps\Portable",
            registry_architecture="64 位注册表",
        )

        with self.assertRaisesRegex(InstallerError, "no registered uninstall command"):
            uninstall_application(application)
