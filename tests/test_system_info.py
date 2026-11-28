import unittest
from unittest.mock import patch

from installer import Package
from services.system_info import (
    ComputerInfo,
    detect_computer_info,
    package_compatibility_issues,
)


class SystemInfoTests(unittest.TestCase):
    def test_detects_windows_version_architecture_and_hardware_summary(self) -> None:
        def set_total_memory(pointer: object) -> int:
            pointer._obj.ullTotalPhys = 16 * 1024**3
            return 1

        with (
            patch(
                "services.system_info.platform.win32_ver",
                return_value=("10", "10.0.22631", "", ""),
            ),
            patch("services.system_info.platform.win32_edition", return_value="Professional"),
            patch("services.system_info.platform.machine", return_value="AMD64"),
            patch("services.system_info.platform.processor", return_value="Test CPU"),
            patch("services.system_info.platform.node", return_value="TEST-PC"),
            patch("services.system_info.os.cpu_count", return_value=8),
            patch(
                "services.system_info.ctypes.windll.kernel32.GlobalMemoryStatusEx",
                side_effect=set_total_memory,
            ),
        ):
            info = detect_computer_info()

        self.assertEqual(info.computer_name, "TEST-PC")
        self.assertEqual(info.operating_system_family, "Windows 11")
        self.assertIn("Build 22631", info.operating_system)
        self.assertEqual(info.architecture, "x64")
        self.assertEqual(info.processor, "Test CPU")
        self.assertEqual(info.logical_processors, "8")
        self.assertEqual(info.memory, "16.0 GB")

    def test_warns_when_package_system_or_architecture_does_not_match(self) -> None:
        package = Package(
            id="sample",
            name="Sample",
            enabled=True,
            file_name="sample.exe",
            download_url="",
            sha256="a" * 64,
            silent_args=("/S",),
            target_os="Windows 10",
            target_architecture="ARM64",
        )
        current_system = ComputerInfo(
            computer_name="TEST-PC",
            operating_system="Windows 11 Professional (Build 22631)",
            operating_system_family="Windows 11",
            architecture="x64",
            processor="Test CPU",
            logical_processors="8",
            memory="16.0 GB",
        )

        issues = package_compatibility_issues(package, current_system)

        self.assertEqual(len(issues), 2)
        self.assertTrue(any("目标系统" in issue for issue in issues))
        self.assertTrue(any("目标架构" in issue for issue in issues))

    def test_windows_10_and_11_package_matches_current_windows_11(self) -> None:
        package = Package(
            id="sample",
            name="Sample",
            enabled=True,
            file_name="sample.exe",
            download_url="",
            sha256="a" * 64,
            silent_args=("/S",),
            target_os="Windows 10/11",
            target_architecture="x64",
        )
        current_system = ComputerInfo(
            computer_name="TEST-PC",
            operating_system="Windows 11 Professional (Build 22631)",
            operating_system_family="Windows 11",
            architecture="x64",
            processor="Test CPU",
            logical_processors="8",
            memory="16.0 GB",
        )

        self.assertEqual(package_compatibility_issues(package, current_system), [])


if __name__ == "__main__":
    unittest.main()
