import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("CODEX_NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="cn_data_"))

from codex_nightshift import config  # noqa: E402


class ConfigTests(unittest.TestCase):
    def test_invalid_values_fall_back_without_changing_defaults(self):
        original = config.CONFIG_PATH
        root = Path(tempfile.mkdtemp(prefix="cn_config_"))
        config.CONFIG_PATH = root / "config.json"
        config.CONFIG_PATH.write_text(
            json.dumps(
                {
                    "watch": {"idle_min": "soon", "max_resumes_per_cycle": 2},
                    "resume": {
                        "sandbox": "",
                        "skip_git_repo_check": False,
                        "extra_args": "--profile work",
                    },
                    "codex_cmd": 12,
                }
            ),
            encoding="utf-8",
        )
        try:
            loaded = config.load_config()
        finally:
            config.CONFIG_PATH = original

        self.assertEqual(loaded["watch"]["idle_min"], config.DEFAULTS["watch"]["idle_min"])
        self.assertEqual(loaded["watch"]["max_resumes_per_cycle"], 2)
        self.assertEqual(loaded["resume"]["sandbox"], "workspace-write")
        self.assertFalse(loaded["resume"]["skip_git_repo_check"])
        self.assertEqual(loaded["resume"]["extra_args"], ["--profile", "work"])
        self.assertEqual(loaded["codex_cmd"], "")
        self.assertEqual(config.DEFAULTS["resume"]["sandbox"], "workspace-write")
        self.assertEqual(config.DEFAULTS["resume"]["extra_args"], [])
        self.assertTrue(config.DEFAULTS["resume"]["skip_git_repo_check"])

    def test_non_object_config_uses_defaults(self):
        original = config.CONFIG_PATH
        root = Path(tempfile.mkdtemp(prefix="cn_config_"))
        config.CONFIG_PATH = root / "config.json"
        config.CONFIG_PATH.write_text("[]\n", encoding="utf-8")
        try:
            loaded = config.load_config()
        finally:
            config.CONFIG_PATH = original
        self.assertEqual(loaded["resume"]["sandbox"], "workspace-write")
        self.assertTrue(loaded["resume"]["skip_git_repo_check"])

    def test_app_managed_cli_wins_over_npm_and_path(self):
        root = Path(tempfile.mkdtemp(prefix="cn_codex_bin_"))
        older = root / "Local" / "OpenAI" / "Codex" / "bin" / "0.1.0" / "codex.exe"
        newer = root / "Local" / "OpenAI" / "Codex" / "bin" / "0.2.0" / "codex.exe"
        older.parent.mkdir(parents=True)
        newer.parent.mkdir(parents=True)
        older.write_bytes(b"")
        newer.write_bytes(b"")
        os.utime(older, (1_000, 1_000))
        os.utime(newer, (2_000, 2_000))
        npm = root / "Roaming" / "npm" / "codex.cmd"
        npm.parent.mkdir(parents=True)
        npm.write_bytes(b"")
        path_cli = root / "path" / "codex"
        path_cli.parent.mkdir()
        path_cli.write_bytes(b"")

        original_which = config.shutil.which
        previous_local = os.environ.get("LOCALAPPDATA")
        previous_appdata = os.environ.get("APPDATA")
        config.shutil.which = lambda name: str(path_cli)
        os.environ["LOCALAPPDATA"] = str(root / "Local")
        os.environ["APPDATA"] = str(root / "Roaming")

        def first_existing(candidates: list[str]) -> str | None:
            for candidate in candidates:
                if Path(candidate).exists():
                    return candidate
            return None

        try:
            chosen = first_existing(config.iter_codex_candidates("nt"))
            newer.unlink()
            older.unlink()
            npm_chosen = first_existing(config.iter_codex_candidates("nt"))
            npm.unlink()
            path_chosen = first_existing(config.iter_codex_candidates("nt"))
            explicit = config.find_codex_cmd({"codex_cmd": "C:/tools/codex.exe"})
        finally:
            config.shutil.which = original_which
            if previous_local is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = previous_local
            if previous_appdata is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = previous_appdata

        self.assertEqual(chosen, str(newer))
        self.assertEqual(npm_chosen, str(npm))
        self.assertEqual(path_chosen, str(path_cli))
        self.assertEqual(explicit, "C:/tools/codex.exe")


if __name__ == "__main__":
    unittest.main()
