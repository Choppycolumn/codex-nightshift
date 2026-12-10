from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import LOG_DIR, coerce_extra_args, find_codex_cmd, load_config
from .state import load_registry, update_thread
from .transcripts import SessionInfo, SessionStatus, analyze_session, latest_quota

LIMIT_MARKERS = (
    "usage limit",
    "rate limit",
    "limit reached",
    "try again at",
    "weekly limit",
)
WATCH_LOCK = LOG_DIR.parent / "watch.lock"
WATCH_LOG_MAX_BYTES = 512 * 1024
WATCH_LOG_BACKUPS = 3
IDLE_HEARTBEAT_SEC = 3600


def _rotate_watch_log(path: Path) -> None:
    try:
        if path.stat().st_size < WATCH_LOG_MAX_BYTES:
            return
    except OSError:
        return

    for index in range(WATCH_LOG_BACKUPS, 0, -1):
        source = path if index == 1 else path.with_name(f"{path.name}.{index - 1}")
        target = path.with_name(f"{path.name}.{index}")
        if not source.exists():
            continue
        target.unlink(missing_ok=True)
        source.replace(target)


def _log(message: str) -> None:
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / "watch.log"
        _rotate_watch_log(log_path)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        return


def _write_resume_log(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        _log(f"could not write resume log {path.name}: {exc}")


def prompt_preview(text: str, limit: int = 160) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


@dataclass
class RunResult:
    success: bool
    hit_limit: bool
    returncode: int
    log_path: Path
    command: list[str]
    retry_at: float | None = None
    detail: str = ""

    @property
    def outcome(self) -> str:
        if self.success:
            return "success"
        return "limit" if self.hit_limit else "failed"


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _effective_prompt(config: dict[str, Any], prompt: str = "") -> str:
    return prompt.strip() or str(config["resume"]["prompt"])


def _retry_at_from_output(output: str, now: float | None = None) -> float | None:
    match = re.search(
        r"try again at\s+(\d{1,2}):(\d{2})\s*([ap]m)", output, re.IGNORECASE
    )
    if match is None:
        return None
    current = datetime.fromtimestamp(now or time.time()).astimezone()
    hour = int(match.group(1)) % 12
    if match.group(3).lower() == "pm":
        hour += 12
    candidate = current.replace(
        hour=hour, minute=int(match.group(2)), second=0, microsecond=0
    )
    if candidate.timestamp() <= current.timestamp() + 60:
        candidate += timedelta(days=1)
    return candidate.timestamp()


def build_resume_command(session_id: str, config: dict[str, Any]) -> list[str]:
    resume = config["resume"]
    command = [
        find_codex_cmd(config),
        "exec",
        "--json",
        "--sandbox",
        str(resume["sandbox"]),
    ]
    if resume.get("skip_git_repo_check", True) is not False:
        command.append("--skip-git-repo-check")
    command.extend(coerce_extra_args(resume.get("extra_args", [])))
    command.extend(["resume", session_id, "-"])
    return command


def resume_session(
    session: SessionInfo,
    config: dict[str, Any] | None = None,
    dry_run: bool = False,
    prompt: str = "",
) -> RunResult:
    config = config or load_config()
    effective_prompt = _effective_prompt(config, prompt)
    log_path = LOG_DIR / f"resume-{session.session_id[:8]}-{int(time.time())}.log"
    try:
        command = build_resume_command(session.session_id, config)
    except FileNotFoundError as exc:
        detail = str(exc)
        if not dry_run:
            _log(f"skipping {session.session_id[:8]}: {detail}")
            _write_resume_log(log_path, detail + "\n")
        return RunResult(False, False, 127, log_path, [], detail=detail)

    cwd = session.cwd
    if not Path(cwd).is_dir():
        detail = f"working directory does not exist: {cwd}"
        if not dry_run:
            _log(f"skipping {session.session_id[:8]}: {detail}")
            _write_resume_log(log_path, detail + "\n")
        return RunResult(False, False, 126, log_path, command, detail=detail)
    if dry_run:
        return RunResult(True, False, 0, log_path, command)

    timeout = int(config["resume"]["timeout_min"]) * 60
    _log(f"resuming {session.session_id[:8]} in {cwd}")
    try:
        result = subprocess.run(
            command,
            input=effective_prompt,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_creation_flags(),
        )
        output = (
            f"command: {json.dumps(command)}\n"
            f"cwd: {cwd}\n"
            f"stdin_chars: {len(effective_prompt)}\n"
            f"exit: {result.returncode}\n"
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
        )
        _write_resume_log(log_path, output)
        blob = (result.stdout + result.stderr).lower()
        hit_limit = any(marker in blob for marker in LIMIT_MARKERS)
        retry_at = _retry_at_from_output(blob) if hit_limit else None
        return RunResult(
            result.returncode == 0 and not hit_limit,
            hit_limit,
            result.returncode,
            log_path,
            command,
            retry_at,
        )
    except subprocess.TimeoutExpired as exc:
        _write_resume_log(log_path, f"timeout after {timeout}s\n{exc}")
        return RunResult(False, False, 124, log_path, command, detail=f"timed out after {timeout}s")
    except OSError as exc:
        _write_resume_log(log_path, f"launch error: {exc}\n")
        return RunResult(False, False, 127, log_path, command, detail=f"launch error: {exc}")


def _session_from_entry(entry: dict[str, Any]) -> SessionInfo:
    path = Path(entry["transcript"])
    mtime = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    return SessionInfo(
        session_id=entry["session_id"],
        transcript=path,
        cwd=entry.get("cwd") or str(Path.home()),
        title=entry.get("title") or f"(untitled) {entry['session_id'][:8]}",
        last_active=mtime,
    )


def _parse_run_at(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _schedule_timestamp(schedule: dict[str, Any]) -> float | None:
    run_at = _parse_run_at(str(schedule.get("run_at", "")))
    if run_at is None:
        return None
    return run_at.timestamp()


def _schedule_due(schedule: dict[str, Any], now: float | None = None) -> bool:
    current = now or time.time()
    if not schedule.get("enabled"):
        return False
    if not str(schedule.get("prompt", "")).strip():
        return False
    if float(schedule.get("retry_after", 0)) > current:
        return False
    due_at = _schedule_timestamp(schedule)
    return due_at is not None and due_at <= current


def _advance_scheduled_command(
    schedule: dict[str, Any], result: RunResult, attempted_at: float
) -> dict[str, Any]:
    updated = dict(schedule)
    updated["last_attempt_at"] = attempted_at
    updated["last_result"] = result.outcome
    if result.hit_limit:
        updated["retry_after"] = result.retry_at or attempted_at + 3600
        updated.pop("error", None)
        return updated

    updated.pop("retry_after", None)
    if not result.success:
        updated["enabled"] = False
        updated["error"] = result.detail or f"exit code {result.returncode}"
        return updated

    updated.pop("error", None)
    repeat = str(updated.get("repeat", "once"))
    if repeat == "once":
        updated["enabled"] = False
        updated["last_run_at"] = attempted_at
        return updated

    step = {"hourly": timedelta(hours=1), "daily": timedelta(days=1)}.get(repeat)
    current = _parse_run_at(str(updated.get("run_at", "")))
    if step is None or current is None:
        updated["enabled"] = False
        updated["last_run_at"] = attempted_at
        return updated

    while current.timestamp() <= attempted_at:
        current += step
    updated["run_at"] = current.isoformat(timespec="minutes")
    updated["last_run_at"] = attempted_at
    return updated


class _CycleRunner:
    def __init__(self, config: dict[str, Any], dry_run: bool) -> None:
        self.config = config
        self.watch = config["watch"]
        self.dry_run = dry_run
        self.resumed = 0
        self.global_quota = latest_quota()
        self.blocked_until = (
            self.global_quota.blocked_until() if self.global_quota else None
        )

    def run(self, registry: dict[str, Any]) -> tuple[int, float | None]:
        for session_id, entry in registry["threads"].items():
            if self.resumed >= int(self.watch["max_resumes_per_cycle"]):
                break
            self._process_entry(session_id, entry)
        return self.resumed, self.blocked_until

    def _block_until(self, timestamp: float | int | None) -> None:
        if timestamp:
            self.blocked_until = max(self.blocked_until or 0, timestamp)

    def _process_entry(self, session_id: str, entry: dict[str, Any]) -> None:
        if (
            entry.get("enabled", True)
            and entry.get("last_result") == "failed"
            and entry.get("last_fingerprint")
        ):
            if not self.dry_run:
                update_thread(
                    session_id,
                    enabled=False,
                    pause_reason="previous automatic resume failed; re-enable to retry",
                )
            return
        if not entry.get("enabled", True):
            return
        entry_retry_after = float(entry.get("retry_after", 0))
        if entry.get("last_result") == "limit" and entry_retry_after > time.time():
            self._block_until(entry_retry_after)
            return
        path = Path(entry.get("transcript", ""))
        if not path.exists():
            _log(f"skipping {session_id[:8]}: transcript is missing")
            return

        session = _session_from_entry(entry)
        scheduled = entry.get("scheduled_command") or {}
        if self._process_scheduled(session_id, session, scheduled):
            return
        self._process_interrupted(session_id, entry, session)

    def _process_scheduled(
        self, session_id: str, session: SessionInfo, scheduled: Any
    ) -> bool:
        if not isinstance(scheduled, dict):
            return False
        schedule_retry_after = float(scheduled.get("retry_after", 0))
        if scheduled.get("enabled") and schedule_retry_after > time.time():
            self._block_until(schedule_retry_after)
            return True
        if not _schedule_due(scheduled):
            return False

        wait_until = (
            self.global_quota.blocked_until() if self.global_quota else None
        )
        if wait_until:
            self._block_until(wait_until)
            return True
        last_attempt = float(scheduled.get("last_attempt_at", 0))
        if time.time() - last_attempt < float(self.watch["retry_backoff_sec"]):
            return True

        attempted_at = time.time()
        result = resume_session(
            session,
            config=self.config,
            dry_run=self.dry_run,
            prompt=str(scheduled.get("prompt", "")),
        )
        self.resumed += 1
        if self.dry_run:
            self._log_plan(result, str(scheduled.get("prompt", "")))
        else:
            update_thread(
                session_id,
                scheduled_command=_advance_scheduled_command(
                    scheduled, result, attempted_at
                ),
                last_result=f"scheduled-{result.outcome}",
                last_log=str(result.log_path),
            )
        if self.dry_run and not result.success:
            action = "would skip scheduled command for"
        elif self.dry_run:
            action = "would send scheduled command to"
        else:
            action = "scheduled command finished for"
        _log(
            f"{action} {session_id[:8]}: "
            f"result={'dry-run' if self.dry_run else result.returncode}"
        )
        return True

    def _process_interrupted(
        self, session_id: str, entry: dict[str, Any], session: SessionInfo
    ) -> None:
        status = analyze_session(session, float(self.watch["idle_min"]))
        if not self._should_resume(entry, status):
            return

        quota = self.global_quota or status.quota
        wait_until = quota.blocked_until() if quota else None
        if wait_until:
            self._block_until(wait_until)
            return

        last_attempt = float(entry.get("last_attempt_at", 0))
        if time.time() - last_attempt < float(self.watch["retry_backoff_sec"]):
            return

        attempted_at = time.time()
        result = resume_session(
            status.session,
            config=self.config,
            dry_run=self.dry_run,
            prompt=str(entry.get("resume_prompt", "")),
        )
        self.resumed += 1
        if self.dry_run:
            self._log_plan(result, str(entry.get("resume_prompt", "")))
        else:
            updates: dict[str, Any] = {
                "last_attempt_at": attempted_at,
                "last_fingerprint": status.fingerprint,
                "last_result": result.outcome,
                "last_log": str(result.log_path),
            }
            if result.hit_limit:
                updates["retry_after"] = result.retry_at or attempted_at + 3600
            else:
                updates["retry_after"] = 0
            if not result.success and not result.hit_limit:
                updates["enabled"] = False
                updates["pause_reason"] = (
                    result.detail
                    or f"automatic resume failed with exit code {result.returncode}"
                )
            update_thread(
                session_id,
                **updates,
            )
        if self.dry_run and not result.success:
            action = "would skip"
        elif self.dry_run:
            action = "would resume"
        else:
            action = "resume finished"
        _log(
            f"{action} {session_id[:8]}: "
            f"{status.reason}; result={'dry-run' if self.dry_run else result.returncode}"
        )

    def _should_resume(
        self, entry: dict[str, Any], status: SessionStatus
    ) -> bool:
        if not status.resumable:
            return False
        if entry.get("strict") and status.confidence != "high":
            return False
        if (
            status.confidence != "high"
            and not self.config["resume"]["resume_incomplete"]
        ):
            return False
        return not (
            entry.get("last_fingerprint") == status.fingerprint
            and entry.get("last_result") != "limit"
        )

    def _log_plan(self, result: RunResult, prompt: str) -> None:
        rendered = subprocess.list2cmdline(result.command) if result.command else "(no command)"
        _log("command: " + rendered)
        preview = prompt_preview(_effective_prompt(self.config, prompt))
        if preview:
            _log(f"stdin: {preview}")
        if not result.success:
            _log(f"would not run: {result.detail or result.returncode}")


def run_cycle(dry_run: bool = False) -> tuple[int, float | None]:
    engine = _CycleRunner(load_config(), dry_run)
    return engine.run(load_registry())


def _pid_is_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        process_query_limited_information = 0x1000
        still_active = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            process_query_limited_information, False, pid
        )
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        try:
            if not ctypes.windll.kernel32.GetExitCodeProcess(
                handle, ctypes.byref(exit_code)
            ):
                return False
            return exit_code.value == still_active
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _process_started_at(pid: int) -> float | None:
    if os.name != "nt":
        return None
    import ctypes

    process_query_limited_information = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(
        process_query_limited_information, False, pid
    )
    if not handle:
        return None
    creation = ctypes.c_ulonglong()
    exit_time = ctypes.c_ulonglong()
    kernel = ctypes.c_ulonglong()
    user = ctypes.c_ulonglong()
    try:
        ok = ctypes.windll.kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
        if not ok:
            return None
        return creation.value / 10_000_000 - 11_644_473_600
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _read_watch_lock() -> tuple[int, float | None]:
    try:
        raw = WATCH_LOCK.read_text(encoding="ascii").strip()
        data = json.loads(raw)
        if isinstance(data, dict):
            return int(data["pid"]), float(data.get("started_at", 0)) or None
        return int(data), None
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return 0, None


def _lock_owner_alive() -> bool:
    pid, started_at = _read_watch_lock()
    if not pid or not _pid_is_alive(pid) or started_at is None:
        return False
    if os.name != "nt":
        return True
    actual = _process_started_at(pid)
    return actual is not None and abs(actual - started_at) < 2


def stop_lock_owner() -> bool:
    pid, _ = _read_watch_lock()
    if not pid or not _lock_owner_alive():
        WATCH_LOCK.unlink(missing_ok=True)
        return False
    if os.name == "nt":
        subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=15,
            creationflags=_creation_flags(),
        )
    else:
        os.kill(pid, 15)
    for _ in range(25):
        if not _pid_is_alive(pid):
            break
        time.sleep(0.2)
    if not _pid_is_alive(pid):
        WATCH_LOCK.unlink(missing_ok=True)
    return True


def _acquire_watch_lock() -> None:
    WATCH_LOCK.parent.mkdir(parents=True, exist_ok=True)
    if WATCH_LOCK.exists():
        existing_pid, _ = _read_watch_lock()
        if existing_pid and _lock_owner_alive():
            raise RuntimeError(f"another watcher is already running (pid {existing_pid})")
        WATCH_LOCK.unlink(missing_ok=True)
    try:
        descriptor = os.open(WATCH_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError("another watcher acquired the lock") from exc
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": _process_started_at(os.getpid()) or time.time(),
                }
            )
        )


def watch_forever(poll_sec: float = 0, dry_run: bool = False, once: bool = False) -> None:
    config = load_config()
    poll = poll_sec or float(config["watch"]["poll_interval_sec"])
    grace = float(config["watch"]["reset_grace_sec"])
    _acquire_watch_lock()
    last_idle_log_at = 0.0
    try:
        _log(f"watch started (poll={poll:.0f}s, dry_run={dry_run})")
        while True:
            resumed, blocked_until = run_cycle(dry_run=dry_run)
            if once:
                return
            sleep_for = poll
            if blocked_until:
                sleep_for = min(poll, max(1, blocked_until - time.time() + grace))
            now = time.time()
            if resumed == 0 and now - last_idle_log_at >= IDLE_HEARTBEAT_SEC:
                _log(f"no resumes; sleeping {sleep_for:.0f}s")
                last_idle_log_at = now
            time.sleep(sleep_for)
    finally:
        WATCH_LOCK.unlink(missing_ok=True)
