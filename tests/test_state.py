import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("CODEX_NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="cn_data_"))

from codex_nightshift import state  # noqa: E402


class StateTests(unittest.TestCase):
    def setUp(self):
        self.original_data_dir = state.DATA_DIR
        self.original_registry_path = state.REGISTRY_PATH
        self.root = Path(tempfile.mkdtemp(prefix="cn_state_"))
        state.DATA_DIR = self.root
        state.REGISTRY_PATH = self.root / "adopted.json"

    def tearDown(self):
        state.DATA_DIR = self.original_data_dir
        state.REGISTRY_PATH = self.original_registry_path

    def test_concurrent_mutations_do_not_overwrite_each_other(self):
        state.save_registry({"threads": {"slow": {}, "fast": {}}})
        slow_entered = threading.Event()
        errors = []

        def slow_update():
            try:
                def mutate(registry):
                    slow_entered.set()
                    time.sleep(0.1)
                    registry["threads"]["slow"]["value"] = 1

                state._mutate_registry(mutate)
            except Exception as exc:  # pragma: no cover - surfaced by assertion
                errors.append(exc)

        def fast_update():
            try:
                slow_entered.wait(1)
                state.update_thread("fast", value=2)
            except Exception as exc:  # pragma: no cover - surfaced by assertion
                errors.append(exc)

        first = threading.Thread(target=slow_update)
        second = threading.Thread(target=fast_update)
        first.start()
        second.start()
        first.join(2)
        second.join(2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        threads = state.load_registry()["threads"]
        self.assertEqual(threads["slow"]["value"], 1)
        self.assertEqual(threads["fast"]["value"], 2)

    def test_stale_registry_lock_is_recovered(self):
        state.save_registry({"threads": {"session-1": {}}})
        lock = state._lock_path()
        lock.write_text("stale", encoding="ascii")
        old = time.time() - state.STALE_LOCK_SEC - 1
        os.utime(lock, (old, old))

        state.update_thread("session-1", recovered=True)

        self.assertTrue(state.load_registry()["threads"]["session-1"]["recovered"])
        self.assertFalse(lock.exists())


if __name__ == "__main__":
    unittest.main()
