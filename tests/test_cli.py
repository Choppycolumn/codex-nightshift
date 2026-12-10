import argparse
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("CODEX_NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="cn_data_"))

from codex_nightshift import cli  # noqa: E402
from codex_nightshift.transcripts import SessionInfo  # noqa: E402


class CliTests(unittest.TestCase):
    def test_adopt_reports_directory_and_sandbox(self):
        session = SessionInfo(
            "session-1",
            Path("session.jsonl"),
            "C:/work/api",
            "Fix API",
            datetime.now(timezone.utc),
        )
        originals = {
            "resolve_session": cli.resolve_session,
            "adopt_thread": cli.adopt_thread,
            "load_config": cli.load_config,
        }
        cli.resolve_session = lambda query: session
        cli.adopt_thread = lambda *args: {}
        cli.load_config = lambda: {
            "resume": {"sandbox": "workspace-write", "skip_git_repo_check": True}
        }
        args = argparse.Namespace(last=False, session="session-1", strict=False)
        output = io.StringIO()
        try:
            with redirect_stdout(output):
                code = cli.cmd_adopt(args)
        finally:
            for name, value in originals.items():
                setattr(cli, name, value)
        text = output.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("C:/work/api", text)
        self.assertIn("workspace-write", text)
        self.assertIn("not a git repo", text)

    def test_status_shows_why_automatic_execution_stopped(self):
        root = Path(tempfile.mkdtemp(prefix="cn_status_"))
        originals = {
            "load_config": cli.load_config,
            "load_registry": cli.load_registry,
            "latest_quota": cli.latest_quota,
        }
        cli.load_config = lambda: {"watch": {"idle_min": 5}}
        cli.latest_quota = lambda: None
        cli.load_registry = lambda: {
            "threads": {
                "abcd1234ef": {
                    "session_id": "abcd1234ef",
                    "transcript": str(root / "missing.jsonl"),
                    "title": "Fix tests",
                    "enabled": False,
                    "pause_reason": "working directory does not exist: C:/gone",
                    "scheduled_command": {"error": "exit code 1"},
                }
            }
        }
        output = io.StringIO()
        try:
            with redirect_stdout(output):
                code = cli.cmd_status(argparse.Namespace())
        finally:
            for name, value in originals.items():
                setattr(cli, name, value)
        text = output.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("working directory does not exist", text)
        self.assertIn("exit code 1", text)


if __name__ == "__main__":
    unittest.main()
