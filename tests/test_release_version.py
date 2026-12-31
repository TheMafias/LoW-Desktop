from pathlib import Path
import unittest
from game.version import VERSION


class ReleaseVersion(unittest.TestCase):
    def test_windows_release_matches_game(self):
        root = Path(__file__).resolve().parents[1]
        launcher = (root / "Launcher.cs").read_text()
        for key in ("AssemblyVersion", "AssemblyFileVersion"):
            self.assertIn(f'{key}("{VERSION}.0")', launcher)
        self.assertIn(f'AssemblyInformationalVersion("{VERSION}")', launcher)
        self.assertIn(f"/v{VERSION}/Lords-of-War-v{VERSION}-Windows-x64-Launcher.zip",
                      (root / "README.md").read_text(encoding="utf8"))
        self.assertIn(f"v{VERSION}", (root / "Read me.txt").read_text(encoding="utf8"))
