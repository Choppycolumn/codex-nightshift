from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

from .config import DATA_DIR, REGISTRY_PATH

LOCK_TIMEOUT_SEC = 5.0
STALE_LOCK_SEC = 30.0
T = TypeVar("T")


def _lock_path() -> Path:
    return REGISTRY_PATH.with_suffix(".lock")


@contextmanager
def _registry_lock(timeout_sec: float = LOCK_TIMEOUT_SEC) -> Iterator[None]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = _lock_path()
    token = f"{os.getpid()}:{threading.get_ident()}:{time.time_ns()}"
    deadline = time.monotonic() + timeout_sec

    while True:
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > STALE_LOCK_SEC:
                    path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for the registry lock")
            time.sleep(0.02)
            continue

        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(token)
        break

    try:
        yield
    finally:
        try:
            if path.read_text(encoding="ascii") == token:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def load_registry() -> dict[str, Any]:
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        if isinstance(data.get("threads"), dict):
            return data
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    return {"threads": {}}


def save_registry(registry: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp = REGISTRY_PATH.with_suffix(".tmp")
    temp.write_text(
        json.dumps(registry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    temp.replace(REGISTRY_PATH)


def _mutate_registry(mutator: Callable[[dict[str, Any]], T]) -> T:
    with _registry_lock():
        registry = load_registry()
        result = mutator(registry)
        save_registry(registry)
        return result


def _patch_thread(session_id: str, **updates: Any) -> bool:
    def mutate(registry: dict[str, Any]) -> bool:
        entry = registry["threads"].get(session_id)
        if entry is None:
            return False
        entry.update(updates)
        return True

    return _mutate_registry(mutate)


def adopt_thread(
    session_id: str, transcript: Path, cwd: str, title: str, strict: bool = False
) -> dict[str, Any]:
    def mutate(registry: dict[str, Any]) -> dict[str, Any]:
        previous = registry["threads"].get(session_id, {})
        entry = {
            **previous,
            "session_id": session_id,
            "transcript": str(transcript),
            "cwd": cwd,
            "title": title,
            "strict": strict,
            "enabled": True,
            "adopted_at": previous.get("adopted_at", time.time()),
        }
        if previous and not previous.get("enabled", True):
            entry.update(
                last_attempt_at=0,
                last_fingerprint="",
                last_result="",
                retry_after=0,
                pause_reason="",
            )
        registry["threads"][session_id] = entry
        return entry

    return _mutate_registry(mutate)


def remove_thread(query: str) -> str | None:
    def mutate(registry: dict[str, Any]) -> str | None:
        matches = [
            sid for sid in registry["threads"] if sid == query or sid.startswith(query)
        ]
        if len(matches) != 1:
            return None
        session_id = matches[0]
        del registry["threads"][session_id]
        return session_id

    return _mutate_registry(mutate)


def update_thread(session_id: str, **updates: Any) -> None:
    _patch_thread(session_id, **updates)


def set_thread_strict(session_id: str, strict: bool) -> bool:
    return _patch_thread(session_id, strict=strict)


def set_thread_prompt(session_id: str, prompt: str) -> bool:
    return _patch_thread(session_id, resume_prompt=prompt.strip())


def set_thread_schedule(session_id: str, schedule: dict[str, Any]) -> bool:
    return _patch_thread(session_id, scheduled_command=schedule)
