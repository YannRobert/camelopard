import ntpath
import posixpath
import unittest
from pathlib import Path
from unittest import mock

from camelopard import paths


class PathsTest(unittest.TestCase):

    def on(
            self,
            platform,
            environ
    ):
        # The simulated system's path rules, not the machine's: since Python 3.13, Windows no longer counts
        # "/xdg/config" (no drive) as absolute, which Linux does.
        return mock.patch.multiple(
            "camelopard.paths",
            # A copy built at run time, as sys.platform is: a literal would be the very object of the code's
            # own "win32" or "darwin", and hide a comparison by identity.
            sys=mock.Mock(platform="".join(list(platform))),
            os=mock.Mock(environ=environ, path=ntpath if platform == "win32" else posixpath)
        )

    def test_linux_follows_xdg(self):
        with self.on("linux", {"XDG_CONFIG_HOME": "/xdg/config", "XDG_CACHE_HOME": "/xdg/cache"}):
            self.assertEqual(
                paths.default_config_file(),
                Path("/xdg/config/camelopard/config.json")
            )
            self.assertEqual(
                paths.cache_dir(),
                Path("/xdg/cache/camelopard")
            )

    def test_linux_ignores_relative_xdg_value(self):
        with self.on("linux", {"XDG_CACHE_HOME": "relative"}):
            self.assertEqual(
                paths.cache_dir(),
                Path.home() / ".cache" / "camelopard"
            )

    def test_other_unix_follows_xdg(self):
        # Cygwin sorts before "darwin" and must not be taken for macOS.
        with self.on("cygwin", {"XDG_CONFIG_HOME": "/xdg/config", "XDG_CACHE_HOME": "/xdg/cache"}):
            self.assertEqual(
                paths.default_config_file(),
                Path("/xdg/config/camelopard/config.json")
            )
            self.assertEqual(
                paths.cache_dir(),
                Path("/xdg/cache/camelopard")
            )

    def test_macos(self):
        with self.on("darwin", {"XDG_CONFIG_HOME": "/xdg/config", "XDG_CACHE_HOME": "/xdg/cache"}):
            self.assertEqual(
                paths.default_config_file(),
                Path.home() / "Library" / "Application Support" / "camelopard" / "config.json"
            )
            self.assertEqual(
                paths.cache_dir(),
                Path.home() / "Library" / "Caches" / "camelopard"
            )

    def test_windows(self):
        with self.on("win32", {"APPDATA": "C:/Roaming", "LOCALAPPDATA": "C:/Local"}):
            self.assertEqual(
                paths.config_dir(),
                Path("C:/Roaming/camelopard")
            )
            self.assertEqual(
                paths.cache_dir(),
                Path("C:/Local/camelopard/cache")
            )

    def test_windows_without_its_variables_falls_back_to_the_profile(self):
        with self.on("win32", {}):
            self.assertEqual(
                paths.config_dir(),
                Path.home() / "AppData" / "Roaming" / "camelopard"
            )
            self.assertEqual(
                paths.cache_dir(),
                Path.home() / "AppData" / "Local" / "camelopard" / "cache"
            )
