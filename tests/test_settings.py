import json
import tempfile
import unittest
from pathlib import Path

from services.settings_service import (
    ApplicationSettings,
    DEFAULT_SOFTWARE_DIRECTORY,
    LEGACY_SOFTWARE_DIRECTORIES,
    SettingsError,
    load_settings,
    save_settings,
)


class SettingsServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.settings_path = self.root / "settings.json"
        self.defaults = ApplicationSettings(
            online_download_directory=DEFAULT_SOFTWARE_DIRECTORY / "OnlineDownloads",
            offline_package_directory=DEFAULT_SOFTWARE_DIRECTORY / "OfflinePackages",
            software_install_directory=Path(r"D:\Program Files"),
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_loads_default_values_when_settings_file_is_missing(self) -> None:
        loaded = load_settings(self.settings_path, self.defaults, self.root)

        self.assertEqual(loaded, self.defaults)

    def test_migrates_legacy_directory_values(self) -> None:
        self.settings_path.write_text(
            json.dumps(
                {
                    "onlineDownloadDirectory": str(
                        LEGACY_SOFTWARE_DIRECTORIES[0] / "OnlineDownloads"
                    ),
                    "offlinePackageDirectory": str(
                        LEGACY_SOFTWARE_DIRECTORIES[1] / "OfflinePackages"
                    ),
                }
            ),
            encoding="utf-8",
        )

        loaded = load_settings(self.settings_path, self.defaults, self.root)

        self.assertEqual(loaded.online_download_directory, self.defaults.online_download_directory)
        self.assertEqual(loaded.offline_package_directory, self.defaults.offline_package_directory)
        self.assertEqual(loaded.software_install_directory, self.defaults.software_install_directory)

    def test_preserves_custom_directories(self) -> None:
        custom = ApplicationSettings(
            online_download_directory=self.root / "online",
            offline_package_directory=self.root / "offline",
            software_install_directory=self.root / "install-root",
        )
        self.settings_path.write_text(
            json.dumps(
                {
                    "onlineDownloadDirectory": str(custom.online_download_directory),
                    "offlinePackageDirectory": str(custom.offline_package_directory),
                    "softwareInstallDirectory": str(custom.software_install_directory),
                }
            ),
            encoding="utf-8",
        )

        loaded = load_settings(self.settings_path, self.defaults, self.root)

        self.assertEqual(loaded, custom)

    def test_saves_settings_atomically_and_creates_data_directories(self) -> None:
        data_directory = self.root / "app-data"
        online_directory = self.root / "online"
        offline_directory = self.root / "offline"
        install_directory = self.root / "install-root"

        saved = save_settings(
            self.settings_path,
            data_directory,
            str(online_directory),
            str(offline_directory),
            str(install_directory),
        )

        self.assertEqual(
            saved,
            ApplicationSettings(online_directory, offline_directory, install_directory),
        )
        self.assertTrue(online_directory.is_dir())
        self.assertTrue(offline_directory.is_dir())
        self.assertEqual(
            json.loads(self.settings_path.read_text(encoding="utf-8"))[
                "softwareInstallDirectory"
            ],
            str(install_directory),
        )
        self.assertEqual(list(data_directory.glob(".settings.*.tmp")), [])

    def test_rejects_relative_paths(self) -> None:
        with self.assertRaisesRegex(SettingsError, "绝对路径"):
            save_settings(
                self.settings_path,
                self.root,
                "relative-online",
                str(self.root / "offline"),
                str(self.root / "install"),
            )

    def test_reports_invalid_settings_json(self) -> None:
        self.settings_path.write_text("{", encoding="utf-8")

        with self.assertRaisesRegex(SettingsError, "Could not load settings"):
            load_settings(self.settings_path, self.defaults, self.root)


if __name__ == "__main__":
    unittest.main()
