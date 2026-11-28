import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from installer import InstalledApplication, Package
from main import InstallerApp


class InstallFlowTests(unittest.TestCase):
    def test_online_and_offline_use_shared_target_and_report_install_location(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            app = InstallerApp.__new__(InstallerApp)
            app.install_root_directory = root / "Program Files"
            app.app_dir = root
            app.cache_dir = root / "cache"
            app.event_queue = queue.Queue()
            package = Package(
                id="widget",
                name="Widget",
                enabled=True,
                file_name="widget.exe",
                download_url="https://example.com/widget.exe",
                sha256="a" * 64,
                silent_args=("/S",),
                installer_type="NSIS EXE",
                silent_supported=True,
            )
            detected_application = InstalledApplication(
                display_name="Widget",
                version="2.0",
                install_location=str(root / "Actual Widget"),
                registry_architecture="64 位注册表",
            )

            with (
                patch("main.install_package", return_value=0) as install,
                patch(
                    "main.find_installed_applications",
                    side_effect=[{"widget": detected_application}, {}],
                ),
            ):
                app._run_installations([package], "online")
                app._run_installations([package], "offline")

            target_paths = [
                call.args[0].install_path for call in install.call_args_list
            ]
            self.assertEqual(
                target_paths,
                [str(root / "Program Files" / "Widget")] * 2,
            )
            log_messages = []
            while not app.event_queue.empty():
                event, payload = app.event_queue.get_nowait()
                if event == "log":
                    log_messages.append(str(payload))
            self.assertTrue(
                any(str(root / "Actual Widget") in message for message in log_messages)
            )
            path_messages = [
                message for message in log_messages if "安装路径：" in message
            ]
            self.assertTrue(
                any("注册表未确认实际安装目录" in message for message in path_messages)
            )
            self.assertFalse(
                any(str(root / "Program Files" / "Widget") in message for message in path_messages)
            )

    def test_missing_template_falls_back_to_installer_default(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            app = InstallerApp.__new__(InstallerApp)
            app.install_root_directory = root / "Program Files"
            app.app_dir = root
            app.cache_dir = root / "cache"
            app.event_queue = queue.Queue()
            package = Package(
                id="sample-msi",
                name="Sample MSI",
                enabled=True,
                file_name="sample.msi",
                download_url="",
                sha256="a" * 64,
                silent_args=("/qn",),
                installer_type="MSI",
            )

            with (
                patch("main.install_package", return_value=0) as install,
                patch("main.find_installed_applications", return_value={}),
            ):
                app._run_installations([package], "offline")

            prepared_package = install.call_args.args[0]
            self.assertEqual(prepared_package.install_path, "")
            self.assertEqual(prepared_package.install_path_arg, "")
            log_messages = []
            while not app.event_queue.empty():
                event, payload = app.event_queue.get_nowait()
                if event == "log":
                    log_messages.append(str(payload))
            self.assertTrue(
                any("无法传入目标目录" in message for message in log_messages)
            )
            self.assertTrue(
                any("本次将使用安装器默认路径" in message for message in log_messages)
            )
            self.assertTrue(
                any("注册表未确认实际安装目录" in message for message in log_messages)
            )

    def test_manual_exit_code_one_is_checked_without_reporting_install_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            app = InstallerApp.__new__(InstallerApp)
            app.install_root_directory = root / "Program Files"
            app.app_dir = root
            app.cache_dir = root / "cache"
            app.event_queue = queue.Queue()
            package = Package(
                id="sunlogin",
                name="SunloginClient",
                enabled=True,
                file_name="SunloginClient_13.1.0.48900_x64.exe",
                download_url="",
                sha256="a" * 64,
                silent_args=(),
                installer_type="Unrecognized EXE",
                silent_supported=False,
                detection_name="SunloginClient",
            )

            with (
                patch("main.launch_manual_package", return_value=1),
                patch("main.find_installed_applications", return_value={}),
            ):
                app._run_installations([package], "manual")

            events = []
            while not app.event_queue.empty():
                events.append(app.event_queue.get_nowait())
            log_messages = [
                str(payload) for event, payload in events if event == "log"
            ]
            self.assertIn(("done", []), events)
            self.assertTrue(
                any("返回代码 1" in message for message in log_messages)
            )
            self.assertTrue(
                any("注册表未确认实际安装目录" in message for message in log_messages)
            )
            self.assertFalse(any("安装失败" in message for message in log_messages))

    def test_registry_match_without_install_location_does_not_report_target_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            app = InstallerApp.__new__(InstallerApp)
            app.install_root_directory = root / "Program Files"
            app.app_dir = root
            app.cache_dir = root / "cache"
            app.event_queue = queue.Queue()
            package = Package(
                id="widget",
                name="Widget",
                enabled=True,
                file_name="widget.exe",
                download_url="https://example.com/widget.exe",
                sha256="a" * 64,
                silent_args=("/S",),
                installer_type="NSIS EXE",
                silent_supported=True,
            )
            matched_without_location = InstalledApplication(
                display_name="Widget",
                version="2.0",
                install_location="",
                registry_architecture="64 位注册表",
            )

            with (
                patch("main.install_package", return_value=0),
                patch(
                    "main.find_installed_applications",
                    return_value={"widget": matched_without_location},
                ),
            ):
                app._run_installations([package], "online")

            log_messages = []
            while not app.event_queue.empty():
                event, payload = app.event_queue.get_nowait()
                if event == "log":
                    log_messages.append(str(payload))
            path_message = next(
                message for message in log_messages if "安装路径：" in message
            )
            self.assertIn("注册表已匹配 Widget", path_message)
            self.assertIn("注册表未提供", path_message)
            self.assertNotIn(str(root / "Program Files" / "Widget"), path_message)


if __name__ == "__main__":
    unittest.main()
