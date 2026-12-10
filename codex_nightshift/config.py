from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
DATA_DIR = Path(
    os.environ.get("CODEX_NIGHTSHIFT_HOME", Path.home() / ".codex-nightshift")
)
CONFIG_PATH = DATA_DIR / "config.json"
REGISTRY_PATH = DATA_DIR / "adopted.json"
LOG_DIR = DATA_DIR / "logs"

DEFAULTS: dict[str, Any] = {
    "codex_cmd": "",
    "watch": {
        "poll_interval_sec": 60,
        "idle_min": 5,
        "lookback_days": 14,
        "retry_backoff_sec": 300,
        "reset_grace_sec": 20,
        "max_resumes_per_cycle": 1,
    },
    "resume": {
        "prompt": (
            "The previous turn was interrupted. Continue from where you left off, "
            "verify the current repository state, and finish the remaining work."
        ),
        "sandbox": "workspace-write",
        # Keep resumes working in directories that are not git checkouts.
        # Set false to let the Codex CLI refuse those directories.
        "skip_git_repo_check": True,
        "timeout_min": 240,
        "resume_incomplete": True,
        "extra_args": [],
    },
    "gui": {
        "port": 8765,
        "session_days": 14,
        "session_limit": 100,
    },
}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _deep_copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _deep_copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_deep_copy(item) for item in value]
    return value


def _as_type(value: Any, default: Any, kind: type) -> Any:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return kind(value)
    except (TypeError, ValueError):
        return default


def coerce_extra_args(value: Any) -> list[str]:
    if isinstance(value, str):
        return [part for part in value.split() if part]
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _normalize(config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(config, dict):
        config = {}
    config = _deep_copy(_merge(DEFAULTS, config))
    for section in ("watch", "resume", "gui"):
        if not isinstance(config.get(section), dict):
            config[section] = _deep_copy(DEFAULTS[section])
    watch = config["watch"]
    watch_defaults = DEFAULTS["watch"]
    for key, kind in (
        ("poll_interval_sec", float),
        ("idle_min", float),
        ("lookback_days", float),
        ("retry_backoff_sec", float),
        ("reset_grace_sec", float),
    ):
        watch[key] = _as_type(watch.get(key), watch_defaults[key], kind)
    watch["max_resumes_per_cycle"] = _as_type(
        watch.get("max_resumes_per_cycle"),
        watch_defaults["max_resumes_per_cycle"],
        int,
    )

    resume = config["resume"]
    resume_defaults = DEFAULTS["resume"]
    sandbox = resume.get("sandbox")
    resume["sandbox"] = (
        sandbox.strip()
        if isinstance(sandbox, str) and sandbox.strip()
        else resume_defaults["sandbox"]
    )
    skip_git_repo_check = resume.get("skip_git_repo_check", True)
    resume["skip_git_repo_check"] = (
        skip_git_repo_check if isinstance(skip_git_repo_check, bool) else True
    )
    resume["timeout_min"] = _as_type(
        resume.get("timeout_min"), resume_defaults["timeout_min"], int
    )
    resume_incomplete = resume.get("resume_incomplete", True)
    resume["resume_incomplete"] = (
        resume_incomplete if isinstance(resume_incomplete, bool) else True
    )
    prompt = resume.get("prompt")
    resume["prompt"] = (
        prompt if isinstance(prompt, str) and prompt.strip() else resume_defaults["prompt"]
    )
    resume["extra_args"] = coerce_extra_args(resume.get("extra_args"))

    gui = config["gui"]
    gui_defaults = DEFAULTS["gui"]
    gui["port"] = _as_type(gui.get("port"), gui_defaults["port"], int)
    gui["session_days"] = _as_type(
        gui.get("session_days"), gui_defaults["session_days"], float
    )
    gui["session_limit"] = _as_type(
        gui.get("session_limit"), gui_defaults["session_limit"], int
    )
    if not isinstance(config.get("codex_cmd"), str):
        config["codex_cmd"] = ""
    return config


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return _normalize(DEFAULTS)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"config must be a JSON object, got {type(raw).__name__}")
        return _normalize(_merge(DEFAULTS, raw))
    except (OSError, ValueError) as exc:
        print(f"warning: could not read {CONFIG_PATH}: {exc}", file=sys.stderr)
        return _normalize(DEFAULTS)


def save_config(config: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def ensure_dirs() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def iter_codex_candidates(platform: str | None = None) -> list[str]:
    candidates: list[str] = []
    if (platform or os.name) == "nt":
        local_bin = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"
        if local_bin.is_dir():
            managed = []
            for path in local_bin.glob("*/codex.exe"):
                try:
                    managed.append((path.stat().st_mtime, path))
                except OSError:
                    continue
            managed.sort(key=lambda item: item[0], reverse=True)
            candidates.extend(str(path) for _, path in managed)
        appdata = Path(os.environ.get("APPDATA", ""))
        candidates.extend(
            str(appdata / "npm" / name) for name in ("codex.cmd", "codex.exe")
        )
    found = shutil.which("codex")
    if found:
        candidates.append(found)
    return candidates


def find_codex_cmd(config: dict[str, Any] | None = None) -> str:
    configured = (config or {}).get("codex_cmd")
    if configured:
        return str(configured)

    for candidate in iter_codex_candidates():
        if candidate and Path(candidate).exists():
            return candidate
    raise FileNotFoundError(
        "Codex CLI was not found. Install the standalone CLI or set codex_cmd in "
        f"{CONFIG_PATH}."
    )
