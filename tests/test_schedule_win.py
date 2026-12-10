import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("CODEX_NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="cn_data_"))

from codex_nightshift import schedule_win  # noqa: E402
from codex_nightshift import runner  # noqa: E402


class ScheduleWindowsTests(unittest.TestCase):
    def test_install_registers_logon_task(self):
        command = schedule_win.install_command(start_now=True)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn", command)
        self.assertIn("Start-ScheduledTask", command)
        self.assertIn("-m codex_nightshift watch", command)
        self.assertIn("-WorkingDirectory", command)
        if os.name == "nt":
            self.assertIn("pythonw.exe", command.lower())

    def test_cleanup_removes_dead_process_lock(self):
        original_lock = runner.WATCH_LOCK
        original_alive = runner._lock_owner_alive
        lock = Path(tempfile.mkdtemp(prefix="cn_lock_")) / "watch.lock"
        lock.write_text("123", encoding="ascii")
        runner.WATCH_LOCK = lock
        runner._lock_owner_alive = lambda: False
        try:
            schedule_win._cleanup_stale_watch_lock(wait_sec=0)
        finally:
            runner.WATCH_LOCK = original_lock
            runner._lock_owner_alive = original_alive
        self.assertFalse(lock.exists())


if __name__ == "__main__":
    unittest.main()
