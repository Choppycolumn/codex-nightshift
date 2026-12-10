# Codex Nightshift

Codex Nightshift explicitly adopts ordinary Codex App or CLI sessions and
resumes unfinished work after a usage-window interruption.

Inspired by [dujunyi416/claude-nightshift](https://github.com/dujunyi416/claude-nightshift).
This is an independent Codex-oriented implementation.

## Graphical control panel

Double-click `codex-nightshift-gui.cmd`, or run:

```powershell
.\codex-nightshift.cmd gui
```

The local dashboard shows recent Codex tasks and lets you choose, per task:

- **Auto resume on:** the background watcher may continue this task.
- **Auto resume off:** the task is never executed by Nightshift.
- **Interrupted or stalled:** resume quota interruptions and idle unfinished turns.
- **Quota exhausted only:** strict mode; ignore ordinary idle unfinished turns.
- **First instruction after resume:** set a task-specific continuation prompt. Leave
  it blank to use the global `resume.prompt` default.
- **Scheduled command:** send a command to a specific conversation at a chosen
  local time, either once, hourly, or daily.

The GUI only listens on `127.0.0.1`. It also provides controls for installing,
starting, and stopping the Windows background watcher.
The dashboard refreshes state automatically, but unsaved text in prompt and
scheduled-command fields is kept as a local draft until you save or disable the
task.

Prompt text is sent to Codex through standard input rather than the Windows
command line, so the GUI does not impose a character limit. Background child
processes are launched without console windows.

Scheduled commands are handled by the same background watcher. At the selected
time, Nightshift runs the same resume command as interruption recovery. The
scheduled text is sent on standard input, not as a shell argument:

```text
codex exec --json --sandbox workspace-write --skip-git-repo-check resume <SESSION_ID> -
```

This is separate from interruption recovery. It can run even if the conversation
is currently complete, because the point is to intentionally give that
conversation a new instruction at a specific time. If a usage window is
exhausted, the command waits for the reset instead of burning retries. Any
other failure turns that schedule off and leaves the time and text in place,
so a transient error does not look like a completed run. Turn the schedule
back on to retry. Interruption recovery for the same conversation keeps going.

When Codex returns an explicit usage-limit error, Nightshift parses the reported
"try again" time and waits until then. Other resume failures pause that task
after the first failed attempt; toggle automatic execution back on to retry.

It is intentionally conservative about which sessions it touches, and explicit
about what an adopted session is allowed to do:

- It only manages sessions you explicitly adopt.
- It never sends warm-up prompts.
- Passive monitoring only reads local JSONL transcripts and consumes no tokens.
- A resume runs in that session's original working directory. The default
  sandbox is `workspace-write`, so Codex can create and edit files there.
  `resume.sandbox` can be changed; `read-only` will not be able to finish work
  that needs to write files.
- `--skip-git-repo-check` is on by default, so a resume also runs when that
  directory is not a git repository. Set `resume.skip_git_repo_check` to
  `false` to let the Codex CLI refuse those directories.
- If the working directory is missing, Nightshift pauses the task instead of
  running in your home directory.
- `--dry-run` shows the command and a preview of the standard-input prompt
  without invoking Codex.

Codex Nightshift reads the local session transcripts under `~/.codex/sessions`.
Those transcripts contain the session ID, original working directory, turn
lifecycle events, and the latest 5-hour and weekly usage-window snapshots.

## How interruption detection works

Nightshift uses Codex transcript lifecycle events instead of trying to infer
completion from the assistant's prose:

- A `task_complete` event means the Codex turn ended, not necessarily that the
  user's task was completed. It counts as **completed** only when it contains a
  non-empty final agent answer.
- A `task_complete` event with no final agent answer means **interrupted** with
  high confidence. This is the pattern seen when Codex stops mid-work and the
  user later has to send "continue".
- A `turn_aborted` event after the latest `task_started` means **stopped**. It
  is not resumed automatically.
- A recent unfinished turn is considered **active** while its transcript is
  still changing.
- A started turn with no later completion or abort event becomes **possibly
  interrupted** after the configured idle period.
- If that unfinished turn also has a matching exhausted quota snapshot, the
  interruption is high confidence. Otherwise it is medium confidence.

There is no perfect way to distinguish a crash, lost process, closed app, or
deliberately abandoned unfinished turn when no terminal event was written.
Strict mode therefore resumes only high-confidence quota interruptions. Normal
mode may also resume medium-confidence idle unfinished turns, but only for
tasks you explicitly enabled.

## Install

Python 3.10 or newer and an executable Codex CLI are required. On Windows,
Nightshift checks the Codex App-managed CLI under
`%LOCALAPPDATA%\OpenAI\Codex\bin` first, then `%APPDATA%\npm`, then `PATH`.
An explicit `codex_cmd` always wins, so a stale npm shim does not shadow the
App CLI when both are installed.

```powershell
# Install Codex Nightshift from this directory.
pip install -e .
codex-nightshift doctor
```

If `doctor` cannot launch Codex, install the standalone CLI or create the config
and set `codex_cmd` to the full path of an executable Codex CLI:

```powershell
codex-nightshift config
```

## Typical workflow

On Windows, commands can be run directly from this source directory without
installing the package:

```powershell
.\codex-nightshift.cmd doctor
```

List recent ordinary sessions:

```powershell
.\codex-nightshift.cmd sessions --verbose
```

Adopt the most recent session:

```powershell
.\codex-nightshift.cmd adopt --last
```

Preview watcher behavior:

```powershell
.\codex-nightshift.cmd watch --dry-run --once
```

Start the watcher:

```powershell
.\codex-nightshift.cmd watch
```

Install the watcher as a Windows logon background task and start it now:

```powershell
.\codex-nightshift.cmd background install --start-now
.\codex-nightshift.cmd background status
```

The background task does not adopt sessions by itself. It only watches sessions
you explicitly adopted. Stop or remove it with:

```powershell
.\codex-nightshift.cmd background stop
.\codex-nightshift.cmd background remove
```

The scheduled task points at the current source directory. If you move the
directory later, run `background install` again from the new location.
After upgrading this source tree, run `background install --start-now` or use
the GUI's background button once so the watcher process reloads the new code.

When an adopted session ends with an unfinished turn, Nightshift waits until
any exhausted usage window resets, then invokes Codex in that session's
working directory. With the default configuration the command is:

```text
codex exec --json --sandbox workspace-write --skip-git-repo-check resume <SESSION_ID> -
```

The continuation prompt is passed through standard input. `workspace-write`
means the resumed turn can edit files in that directory, including when the
directory is not a git checkout. Adoption is the confirmation for that.
`codex-nightshift adopt` prints the directory and sandbox before the watcher
runs, and `watch --dry-run` prints the command it would use.

Use strict mode if you only want automatic resume when the transcript contains
an exhausted usage-window snapshot:

```powershell
.\codex-nightshift.cmd adopt --last --strict
```

Stop managing a session:

```powershell
.\codex-nightshift.cmd unadopt <SESSION_ID_OR_PREFIX>
```

## Runtime design

- Registry changes use a short cross-process transaction lock, so GUI saves and
  watcher results cannot overwrite each other.
- Transcript analysis is cached by file size and modification time. Live idle
  state is still recalculated on every refresh, while unchanged JSONL files are
  not reparsed.
- `watch.log` records an idle heartbeat at most once per hour and rotates at
  512 KiB with three backups. Resume attempts and failures are always logged.

## Configuration

`codex-nightshift config` writes `~/.codex-nightshift/config.json`. Missing
keys use the defaults below. Invalid numbers and types fall back to those
defaults instead of crashing the watcher. `resume.extra_args` must be a list
of strings; a single string is split on whitespace.

```json
{
  "codex_cmd": "",
  "watch": {
    "poll_interval_sec": 60,
    "idle_min": 5,
    "lookback_days": 14,
    "retry_backoff_sec": 300,
    "reset_grace_sec": 20,
    "max_resumes_per_cycle": 1
  },
  "resume": {
    "prompt": "The previous turn was interrupted. Continue from where you left off, verify the current repository state, and finish the remaining work.",
    "sandbox": "workspace-write",
    "skip_git_repo_check": true,
    "timeout_min": 240,
    "resume_incomplete": true,
    "extra_args": []
  }
}
```

`sandbox` is passed through to `codex exec --sandbox`. `workspace-write` is
the default because finishing an interrupted turn usually has to edit the
repository. `read-only` and `danger-full-access` are also accepted by current
Codex CLIs; the latter is broader than this tool needs. Leave
`skip_git_repo_check` true unless every adopted session lives in a git
checkout and you want Codex itself to reject the others.

`doctor` prints the sandbox and whether the git repository check is skipped.

## Commands

| Command | Purpose |
| --- | --- |
| `status` | Show the latest usage windows and adopted session states |
| `sessions` | List recent ordinary Codex App/CLI sessions |
| `adopt` | Allow Nightshift to resume one session |
| `unadopt` | Stop managing a session |
| `scan` | Show adopted sessions that currently look interrupted |
| `resume` | Resume now or process adopted sessions once |
| `watch` | Continuously monitor and resume adopted sessions |
| `background` | Install, start, stop, inspect, or remove the Windows watcher task |
| `gui` | Open the graphical task selection panel |
| `config` | Create and show the JSON configuration |
| `doctor` | Verify the standalone Codex CLI |

## Safety and limitations

An idle unfinished turn is not always caused by a usage limit. It may also mean
the App was closed, the machine restarted, or the user deliberately stopped a
turn. Explicit adoption is the confirmation to resume that session. Use
`--strict` when false positives are unacceptable.

Adopting the wrong session matters because the default resume can edit files
in that session's working directory, and it does so even when the directory is
not a git repository. Turn automatic execution off, or `unadopt` the session,
to stop that. Nightshift does not fall back to your home directory when the
recorded directory is gone; it pauses the task and records the reason. The
dashboard shows the full directory on each task, and `status` shows a pause
reason when automatic execution is off.

Codex resumes at the conversation level, not from the exact interrupted token.
The continuation prompt asks Codex to inspect current repository state before
finishing the remaining work.

The transcript format is an internal local format and may change in future
Codex releases. Run `codex-nightshift scan` and a dry run after upgrades.
