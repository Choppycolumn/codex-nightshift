import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("CODEX_HOME", tempfile.mkdtemp(prefix="cn_codex_"))
os.environ.setdefault("CODEX_NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="cn_data_"))

from codex_nightshift import runner  # noqa: E402
from codex_nightshift.transcripts import SessionInfo  # noqa: E402


class RunnerTests(unittest.TestCase):
    def test_watch_log_rotates_when_size_limit_is_reached(self):
        original_dir = runner.LOG_DIR
        original_limit = runner.WATCH_LOG_MAX_BYTES
        root = Path(tempfile.mkdtemp(prefix="cn_logs_"))
        runner.LOG_DIR = root
        runner.WATCH_LOG_MAX_BYTES = 20
        (root / "watch.log").write_text("x" * 20, encoding="utf-8")
        try:
            runner._log("watch heartbeat")
        finally:
            runner.LOG_DIR = original_dir
            runner.WATCH_LOG_MAX_BYTES = original_limit

        self.assertTrue((root / "watch.log.1").exists())
        self.assertIn("watch heartbeat", (root / "watch.log").read_text(encoding="utf-8"))

    def test_resume_command_is_noninteractive_and_workspace_scoped(self):
        config = {
            "codex_cmd": "codex",
            "resume": {
                "sandbox": "workspace-write",
                "prompt": "continue",
                "extra_args": [],
            },
        }
        original = runner.find_codex_cmd
        runner.find_codex_cmd = lambda config: "codex"
        try:
            command = runner.build_resume_command("session-1", config)
            config["resume"]["skip_git_repo_check"] = False
            config["resume"]["extra_args"] = "--profile work"
            checked = runner.build_resume_command("session-1", config)
        finally:
            runner.find_codex_cmd = original
        self.assertEqual(
            command,
            [
                "codex",
                "exec",
                "--json",
                "--sandbox",
                "workspace-write",
                "--skip-git-repo-check",
                "resume",
                "session-1",
                "-",
            ],
        )
        self.assertNotIn("--skip-git-repo-check", checked)
        self.assertIn("--profile", checked)
        self.assertIn("work", checked)

    def test_task_prompt_overrides_default_and_blank_falls_back(self):
        config = {
            "codex_cmd": "codex",
            "resume": {
                "sandbox": "workspace-write",
                "prompt": "default prompt",
                "extra_args": [],
            },
        }
        original = runner.find_codex_cmd
        runner.find_codex_cmd = lambda config: "codex"
        try:
            custom = runner._effective_prompt(config, "custom prompt")
            fallback = runner._effective_prompt(config, "  ")
        finally:
            runner.find_codex_cmd = original
        self.assertEqual(custom, "custom prompt")
        self.assertEqual(fallback, "default prompt")

    def test_retry_time_is_parsed_from_limit_message(self):
        now = datetime(2026, 6, 18, 10, 55, tzinfo=timezone.utc).timestamp()
        retry_at = runner._retry_at_from_output(
            "You've hit your usage limit. Try again at 2:14 PM.", now=now
        )
        parsed = datetime.fromtimestamp(retry_at).astimezone()
        self.assertEqual((parsed.hour, parsed.minute), (14, 14))

    def test_long_prompt_is_sent_over_stdin(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        session = SessionInfo(
            "session-1",
            transcript,
            str(transcript.parent),
            "test",
            datetime.now(timezone.utc),
        )
        config = {
            "codex_cmd": "codex",
            "resume": {
                "sandbox": "workspace-write",
                "prompt": "default prompt",
                "extra_args": [],
                "timeout_min": 1,
            },
        }
        prompt = "x" * 100_000
        captured = {}
        originals = {
            "find_codex_cmd": runner.find_codex_cmd,
            "run": runner.subprocess.run,
        }
        runner.find_codex_cmd = lambda config: "codex"

        def fake_run(command, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        runner.subprocess.run = fake_run
        try:
            result = runner.resume_session(session, config=config, prompt=prompt)
        finally:
            for attr, value in originals.items():
                setattr(runner, attr, value)
            transcript.unlink(missing_ok=True)
        self.assertTrue(result.success)
        self.assertEqual(result.command[-1], "-")
        self.assertEqual(captured["input"], prompt)
        if os.name == "nt":
            self.assertNotEqual(captured["creationflags"], 0)

    def test_dry_run_does_not_update_adopted_state(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        session = SessionInfo(
            "session-1",
            transcript,
            str(transcript.parent),
            "test",
            datetime.now(timezone.utc),
        )
        config = {
            "watch": {
                "max_resumes_per_cycle": 1,
                "idle_min": 5,
                "retry_backoff_sec": 300,
            },
            "resume": {"resume_incomplete": True},
        }
        registry = {
            "threads": {
                "session-1": {
                    "session_id": "session-1",
                    "transcript": str(transcript),
                    "cwd": str(transcript.parent),
                    "title": "test",
                    "enabled": True,
                    "resume_prompt": "Run targeted tests before continuing.",
                }
            }
        }
        status = SimpleNamespace(
            resumable=True,
            confidence="high",
            reason="quota exhausted",
            session=session,
            fingerprint="fp",
            quota=None,
        )
        originals = {
            "load_config": runner.load_config,
            "load_registry": runner.load_registry,
            "latest_quota": runner.latest_quota,
            "analyze_session": runner.analyze_session,
            "resume_session": runner.resume_session,
            "update_thread": runner.update_thread,
        }
        runner.load_config = lambda: config
        runner.load_registry = lambda: registry
        runner.latest_quota = lambda: None
        runner.analyze_session = lambda *args, **kwargs: status
        prompts = []
        runner.resume_session = lambda *args, **kwargs: (
            prompts.append(kwargs.get("prompt"))
            or runner.RunResult(
                True, False, 0, transcript.with_suffix(".log"), ["codex", "resume"]
            )
        )
        runner.update_thread = lambda *args, **kwargs: self.fail("dry run mutated state")
        try:
            resumed, _ = runner.run_cycle(dry_run=True)
        finally:
            for name, value in originals.items():
                setattr(runner, name, value)
            transcript.unlink(missing_ok=True)
        self.assertEqual(resumed, 1)
        self.assertEqual(prompts, ["Run targeted tests before continuing."])

    def test_watch_lock_rejects_second_watcher(self):
        original = runner.WATCH_LOCK
        runner.WATCH_LOCK = Path(tempfile.mkdtemp(prefix="cn_lock_")) / "watch.lock"
        try:
            runner._acquire_watch_lock()
            with self.assertRaises(RuntimeError):
                runner._acquire_watch_lock()
        finally:
            runner.WATCH_LOCK.unlink(missing_ok=True)
            runner.WATCH_LOCK = original

    def test_stale_legacy_lock_does_not_block_watcher(self):
        original_lock = runner.WATCH_LOCK
        original_alive = runner._pid_is_alive
        lock = Path(tempfile.mkdtemp(prefix="cn_lock_")) / "watch.lock"
        lock.write_text(str(os.getpid()), encoding="ascii")
        runner.WATCH_LOCK = lock
        runner._pid_is_alive = lambda pid: True
        try:
            runner._acquire_watch_lock()
            data = lock.read_text(encoding="ascii")
        finally:
            lock.unlink(missing_ok=True)
            runner.WATCH_LOCK = original_lock
            runner._pid_is_alive = original_alive
        self.assertIn("started_at", data)

    def test_successful_fingerprint_is_not_resumed_twice(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        config = {
            "watch": {
                "max_resumes_per_cycle": 1,
                "idle_min": 5,
                "retry_backoff_sec": 0,
            },
            "resume": {"resume_incomplete": True},
        }
        registry = {
            "threads": {
                "session-1": {
                    "session_id": "session-1",
                    "transcript": str(transcript),
                    "cwd": str(transcript.parent),
                    "title": "test",
                    "enabled": True,
                    "last_fingerprint": "fp",
                    "last_result": "success",
                }
            }
        }
        status = SimpleNamespace(
            resumable=True,
            confidence="high",
            reason="quota exhausted",
            fingerprint="fp",
            quota=None,
        )
        originals = {
            "load_config": runner.load_config,
            "load_registry": runner.load_registry,
            "latest_quota": runner.latest_quota,
            "analyze_session": runner.analyze_session,
            "resume_session": runner.resume_session,
        }
        runner.load_config = lambda: config
        runner.load_registry = lambda: registry
        runner.latest_quota = lambda: None
        runner.analyze_session = lambda *args, **kwargs: status
        runner.resume_session = lambda *args, **kwargs: self.fail("duplicate resume")
        try:
            resumed, _ = runner.run_cycle()
        finally:
            for attr, value in originals.items():
                setattr(runner, attr, value)
            transcript.unlink(missing_ok=True)
        self.assertEqual(resumed, 0)

    def test_failed_resume_pauses_thread_instead_of_retrying(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        config = {
            "watch": {
                "max_resumes_per_cycle": 1,
                "idle_min": 5,
                "retry_backoff_sec": 0,
            },
            "resume": {"resume_incomplete": True},
        }
        registry = {
            "threads": {
                "session-1": {
                    "session_id": "session-1",
                    "transcript": str(transcript),
                    "cwd": str(transcript.parent),
                    "title": "test",
                    "enabled": True,
                }
            }
        }
        session = SessionInfo(
            "session-1",
            transcript,
            str(transcript.parent),
            "test",
            datetime.now(timezone.utc),
        )
        status = SimpleNamespace(
            resumable=True,
            confidence="high",
            reason="turn ended without a final answer",
            session=session,
            fingerprint="fp",
            quota=None,
        )
        updates = {}
        originals = {
            "load_config": runner.load_config,
            "load_registry": runner.load_registry,
            "latest_quota": runner.latest_quota,
            "analyze_session": runner.analyze_session,
            "resume_session": runner.resume_session,
            "update_thread": runner.update_thread,
        }
        runner.load_config = lambda: config
        runner.load_registry = lambda: registry
        runner.latest_quota = lambda: None
        runner.analyze_session = lambda *args, **kwargs: status
        runner.resume_session = lambda *args, **kwargs: runner.RunResult(
            False, False, 1, transcript.with_suffix(".log"), ["codex", "resume"]
        )
        runner.update_thread = lambda session_id, **kwargs: updates.update(kwargs)
        try:
            resumed, _ = runner.run_cycle()
        finally:
            for attr, value in originals.items():
                setattr(runner, attr, value)
            transcript.unlink(missing_ok=True)
        self.assertEqual(resumed, 1)
        self.assertFalse(updates["enabled"])
        self.assertEqual(updates["last_result"], "failed")
        self.assertIn("exit code 1", updates["pause_reason"])

    def test_limit_result_waits_until_reported_retry_time(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        retry_at = datetime.now(timezone.utc).timestamp() + 3600
        config = {
            "watch": {
                "max_resumes_per_cycle": 1,
                "idle_min": 5,
                "retry_backoff_sec": 0,
            },
            "resume": {"resume_incomplete": True},
        }
        entry = {
            "session_id": "session-1",
            "transcript": str(transcript),
            "cwd": str(transcript.parent),
            "title": "test",
            "enabled": True,
        }
        registry = {"threads": {"session-1": entry}}
        session = SessionInfo(
            "session-1",
            transcript,
            str(transcript.parent),
            "test",
            datetime.now(timezone.utc),
        )
        status = SimpleNamespace(
            resumable=True,
            confidence="high",
            reason="quota exhausted",
            session=session,
            fingerprint="fp",
            quota=None,
        )
        updates = {}
        attempts = []
        originals = {
            "load_config": runner.load_config,
            "load_registry": runner.load_registry,
            "latest_quota": runner.latest_quota,
            "analyze_session": runner.analyze_session,
            "resume_session": runner.resume_session,
            "update_thread": runner.update_thread,
        }
        runner.load_config = lambda: config
        runner.load_registry = lambda: registry
        runner.latest_quota = lambda: None
        runner.analyze_session = lambda *args, **kwargs: status
        runner.resume_session = lambda *args, **kwargs: (
            attempts.append(1)
            or runner.RunResult(
                False,
                True,
                1,
                transcript.with_suffix(".log"),
                ["codex", "resume"],
                retry_at,
            )
        )
        runner.update_thread = lambda session_id, **kwargs: updates.update(kwargs)
        try:
            first, _ = runner.run_cycle()
            entry.update(updates)
            second, blocked = runner.run_cycle()
        finally:
            for attr, value in originals.items():
                setattr(runner, attr, value)
            transcript.unlink(missing_ok=True)
        self.assertEqual((first, second), (1, 0))
        self.assertEqual(len(attempts), 1)
        self.assertEqual(updates["retry_after"], retry_at)
        self.assertEqual(blocked, retry_at)

    def test_due_scheduled_command_runs_even_when_session_is_complete(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        config = {
            "watch": {
                "max_resumes_per_cycle": 1,
                "idle_min": 5,
                "retry_backoff_sec": 0,
            },
            "resume": {"resume_incomplete": True},
        }
        registry = {
            "threads": {
                "session-1": {
                    "session_id": "session-1",
                    "transcript": str(transcript),
                    "cwd": str(transcript.parent),
                    "title": "test",
                    "enabled": True,
                    "scheduled_command": {
                        "enabled": True,
                        "run_at": "2000-01-01T00:00",
                        "repeat": "once",
                        "prompt": "Check CI and report back.",
                    },
                }
            }
        }
        updates = {}
        prompts = []
        originals = {
            "load_config": runner.load_config,
            "load_registry": runner.load_registry,
            "latest_quota": runner.latest_quota,
            "analyze_session": runner.analyze_session,
            "resume_session": runner.resume_session,
            "update_thread": runner.update_thread,
        }
        runner.load_config = lambda: config
        runner.load_registry = lambda: registry
        runner.latest_quota = lambda: None
        runner.analyze_session = lambda *args, **kwargs: self.fail("schedule waited for interruption")
        runner.resume_session = lambda *args, **kwargs: (
            prompts.append(kwargs.get("prompt"))
            or runner.RunResult(
                True, False, 0, transcript.with_suffix(".log"), ["codex", "resume"]
            )
        )
        runner.update_thread = lambda session_id, **kwargs: updates.update(kwargs)
        try:
            resumed, _ = runner.run_cycle()
        finally:
            for attr, value in originals.items():
                setattr(runner, attr, value)
            transcript.unlink(missing_ok=True)
        self.assertEqual(resumed, 1)
        self.assertEqual(prompts, ["Check CI and report back."])
        self.assertFalse(updates["scheduled_command"]["enabled"])
        self.assertEqual(updates["last_result"], "scheduled-success")

    def test_failed_scheduled_command_is_not_consumed(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        config = {
            "watch": {
                "max_resumes_per_cycle": 1,
                "idle_min": 5,
                "retry_backoff_sec": 0,
            },
            "resume": {"resume_incomplete": True, "prompt": "continue"},
        }
        registry = {
            "threads": {
                "session-1": {
                    "session_id": "session-1",
                    "transcript": str(transcript),
                    "cwd": str(transcript.parent),
                    "title": "test",
                    "enabled": True,
                    "scheduled_command": {
                        "enabled": True,
                        "run_at": "2000-01-01T00:00",
                        "repeat": "daily",
                        "prompt": "Check CI and report back.",
                    },
                }
            }
        }
        updates = {}
        originals = {
            "load_config": runner.load_config,
            "load_registry": runner.load_registry,
            "latest_quota": runner.latest_quota,
            "analyze_session": runner.analyze_session,
            "resume_session": runner.resume_session,
            "update_thread": runner.update_thread,
        }
        runner.load_config = lambda: config
        runner.load_registry = lambda: registry
        runner.latest_quota = lambda: None
        runner.analyze_session = lambda *args, **kwargs: self.fail("failed schedule still advanced")
        runner.resume_session = lambda *args, **kwargs: runner.RunResult(
            False,
            False,
            1,
            transcript.with_suffix(".log"),
            ["codex", "resume"],
            detail="exit code 1",
        )
        runner.update_thread = lambda session_id, **kwargs: updates.update(kwargs)
        try:
            resumed, _ = runner.run_cycle()
        finally:
            for attr, value in originals.items():
                setattr(runner, attr, value)
            transcript.unlink(missing_ok=True)
        schedule = updates["scheduled_command"]
        self.assertEqual(resumed, 1)
        self.assertFalse(schedule["enabled"])
        self.assertEqual(schedule["run_at"], "2000-01-01T00:00")
        self.assertEqual(schedule["repeat"], "daily")
        self.assertEqual(schedule["error"], "exit code 1")
        self.assertEqual(updates["last_result"], "scheduled-failed")

    def test_missing_directory_does_not_fall_back_to_home(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        missing = transcript.parent / "missing-project"
        session = SessionInfo(
            "session-1",
            transcript,
            str(missing),
            "test",
            datetime.now(timezone.utc),
        )
        config = {
            "watch": {
                "max_resumes_per_cycle": 1,
                "idle_min": 5,
                "retry_backoff_sec": 0,
            },
            "resume": {
                "sandbox": "workspace-write",
                "prompt": "continue",
                "extra_args": [],
                "timeout_min": 1,
                "resume_incomplete": True,
            },
        }
        registry = {
            "threads": {
                "session-1": {
                    "session_id": "session-1",
                    "transcript": str(transcript),
                    "cwd": str(missing),
                    "title": "test",
                    "enabled": True,
                }
            }
        }
        status = SimpleNamespace(
            resumable=True,
            confidence="high",
            reason="quota exhausted",
            session=session,
            fingerprint="fp",
            quota=None,
        )
        updates = {}
        originals = {
            "load_config": runner.load_config,
            "load_registry": runner.load_registry,
            "latest_quota": runner.latest_quota,
            "analyze_session": runner.analyze_session,
            "find_codex_cmd": runner.find_codex_cmd,
            "update_thread": runner.update_thread,
            "run": runner.subprocess.run,
        }
        runner.load_config = lambda: config
        runner.load_registry = lambda: registry
        runner.latest_quota = lambda: None
        runner.analyze_session = lambda *args, **kwargs: status
        runner.find_codex_cmd = lambda config: "codex"
        runner.update_thread = lambda session_id, **kwargs: updates.update(kwargs)
        runner.subprocess.run = lambda *args, **kwargs: self.fail("codex was launched")
        try:
            resumed, _ = runner.run_cycle()
        finally:
            for attr, value in originals.items():
                setattr(runner, attr, value)
            transcript.unlink(missing_ok=True)
        self.assertEqual(resumed, 1)
        self.assertFalse(updates["enabled"])
        self.assertIn("does not exist", updates["pause_reason"])
        self.assertIn(str(missing), updates["pause_reason"])

    def test_missing_codex_cli_pauses_instead_of_crashing(self):
        descriptor, name = tempfile.mkstemp(prefix="cn_transcript_", suffix=".jsonl")
        os.close(descriptor)
        transcript = Path(name)
        session = SessionInfo(
            "session-1",
            transcript,
            str(transcript.parent),
            "test",
            datetime.now(timezone.utc),
        )
        config = {
            "resume": {
                "sandbox": "workspace-write",
                "prompt": "continue",
                "extra_args": [],
                "timeout_min": 1,
            }
        }
        original = runner.find_codex_cmd
        runner.find_codex_cmd = lambda config: (_ for _ in ()).throw(
            FileNotFoundError("Codex CLI was not found")
        )
        try:
            result = runner.resume_session(session, config=config)
        finally:
            runner.find_codex_cmd = original
            transcript.unlink(missing_ok=True)
        self.assertFalse(result.success)
        self.assertEqual(result.returncode, 127)
        self.assertIn("not found", result.detail.lower())


if __name__ == "__main__":
    unittest.main()
