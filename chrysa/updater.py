"""Update check at every launch and self-update, for installs made with ``git clone``; and keeping Veil's yt-dlp current.

Chrysa's code lives in a git checkout, and everything the user owns (library database,
watch history, thumbnails, downloaded details) lives in ``~/.local/share/chrysa``, so updating
means fast-forwarding the checkout. ``run.sh`` then refreshes the Python requirements on the next
launch, and the database migrates itself (see :mod:`chrysa.database`).

The update only ever *fast-forwards*. It is refused, with an explanation, when files in the
checkout were edited or local commits exist, so it can never overwrite someone's changes. A copy
without git (a ZIP download) cannot update itself; it is told that a newer version exists.

Chrysa looks once per launch, in the background, and asks before installing (``apply=False`` first, then
``apply=True`` when the user agrees). yt-dlp, the engine behind Veil's Paste Link, is a separate checkout next
to the Chrysa folder: :func:`update_ytdlp` moves it to yt-dlp's newest release without asking, since sites
change faster than people update. Both only ever touch a checkout that has no local edits.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import __version__

APP_ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/AliAhmed-ui/Chrysa"
VERSION_URL = "https://raw.githubusercontent.com/AliAhmed-ui/Chrysa/main/chrysa/__init__.py"
CHECK_INTERVAL = 24 * 3600  # seconds between automatic checks
LAST_CHECK_SETTING = "update.last_check"
AUTO_SETTING = "update.auto"
DISABLE_ENV = "CHRYSA_NO_UPDATE_CHECK"  # set to 1 to switch the automatic check off (used by the tests)
RESTARTED_ENV = "CHRYSA_RESTARTED"  # set on the copy started after an update: it waits for the old one to quit
YTDLP_REPO = "https://github.com/yt-dlp/yt-dlp.git"

CURRENT, UPDATED, AVAILABLE, BLOCKED, OFFLINE, FAILED = "current", "updated", "available", "blocked", "offline", "failed"

StopFn = Callable[[], bool]
GitFn = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass(slots=True)
class UpdateResult:
    status: str
    message: str
    old_version: str = __version__
    new_version: str | None = None
    installable: bool = True  # False for a copy without git: it can only be downloaded again

    @property
    def reached_github(self) -> bool:
        """Whether the check got an answer (so there is no need to repeat it before tomorrow)."""
        return self.status not in (OFFLINE, FAILED)


def parse_version(text: str | None) -> tuple[int, ...]:
    """``1.2.0`` -> (1, 2, 0); anything unreadable -> ()."""
    return tuple(int(part) for part in re.findall(r"\d+", text or "")[:4])


def version_in(source: str) -> str | None:
    found = re.search(r"""__version__\s*=\s*['"]([^'"]+)['"]""", source)
    return found.group(1) if found else None


def due(last_check: str | None, now: float | None = None) -> bool:
    """True when the last successful check is a day old (or never happened)."""
    try:
        return (now if now is not None else time.time()) - float(last_check) >= CHECK_INTERVAL
    except (TypeError, ValueError):
        return True


def is_git_checkout(root: Path = APP_ROOT) -> bool:
    return (root / ".git").exists()


def find_git() -> str:
    """``git`` from PATH, else the usual Git for Windows folders (a shortcut can start Chrysa without them on PATH)."""
    found = shutil.which("git")
    if found:
        return found
    for variable, tail in (("ProgramFiles", r"Git\cmd\git.exe"), ("ProgramFiles(x86)", r"Git\cmd\git.exe"),
                           ("LocalAppData", r"Programs\Git\cmd\git.exe")):
        base = os.environ.get(variable)
        if base and (candidate := Path(base) / tail).is_file():
            return str(candidate)
    raise FileNotFoundError("git")


def run_git(root: Path, *args: str, timeout: float = 60.0, should_stop: StopFn = lambda: False):
    """Run ``git -C root args`` without prompts or console windows; stops early when asked to."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(
        [find_git(), "-C", str(root), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=env, creationflags=flags,
    )
    waited = 0.0
    while True:
        if should_stop():
            process.kill()
            process.communicate()
            raise TimeoutError("git was stopped")
        try:
            out, err = process.communicate(timeout=0.2)
            return subprocess.CompletedProcess(process.args, process.returncode, out, err)
        except subprocess.TimeoutExpired:
            waited += 0.2
            if waited >= timeout:
                process.kill()
                process.communicate()
                raise TimeoutError("git took too long") from None


def _fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Chrysa update check"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read(65536).decode("utf-8", "replace")


def check_for_update(
    apply: bool = True,
    root: Path = APP_ROOT,
    should_stop: StopFn = lambda: False,
    git: GitFn = run_git,
    fetch_text: Callable[[str], str] = _fetch_text,
    current_version: str = __version__,
) -> UpdateResult:
    """Look for a newer Chrysa and, with ``apply``, install it. Never raises."""
    try:
        if is_git_checkout(root):
            return _update_checkout(apply, root, should_stop, git, current_version)
        return _check_copy(fetch_text, current_version)
    except FileNotFoundError:  # git is not installed
        if is_git_checkout(root):  # a version compare cannot see commits, so never claim "up to date"
            return UpdateResult(
                FAILED, "Could not find git, so Chrysa cannot check for updates. Install Git for Windows "
                "(or add git to PATH) and restart Chrysa.", current_version,
            )
        try:
            return _check_copy(fetch_text, current_version)
        except Exception as error:
            return _unreachable(error, current_version)
    except Exception as error:
        return _unreachable(error, current_version)


def _unreachable(error: Exception, current_version: str) -> UpdateResult:
    if isinstance(error, (urllib.error.URLError, TimeoutError, OSError)):
        return UpdateResult(OFFLINE, "Could not reach GitHub to check for updates.", current_version)
    return UpdateResult(FAILED, f"Update check failed: {type(error).__name__}: {error}", current_version)


def _check_copy(fetch_text: Callable[[str], str], current_version: str) -> UpdateResult:
    latest = version_in(fetch_text(VERSION_URL))
    if latest and parse_version(latest) > parse_version(current_version):
        return UpdateResult(
            AVAILABLE,
            f"Chrysa {latest} is available. This copy was not installed with git, so it cannot update itself: "
            f"get it from {REPO_URL} (git clone makes later updates automatic).",
            current_version, latest, installable=False,
        )
    return UpdateResult(CURRENT, "Chrysa is up to date.", current_version, latest)


def _update_checkout(apply: bool, root: Path, should_stop: StopFn, git: GitFn, current_version: str) -> UpdateResult:
    def run(*args: str, timeout: float = 60.0):
        return git(root, *args, timeout=timeout, should_stop=should_stop)

    fetched = run("fetch", "--quiet", "origin")
    if fetched.returncode != 0:
        return UpdateResult(OFFLINE, "Could not reach GitHub to check for updates.", current_version)
    upstream = run("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    target = upstream.stdout.strip() if upstream.returncode == 0 and upstream.stdout.strip() else "origin/main"
    if run("rev-parse", "--verify", "--quiet", target).returncode != 0:
        return UpdateResult(FAILED, f"Update check failed: no branch {target} to compare with.", current_version)

    counts = run("rev-list", "--left-right", "--count", f"HEAD...{target}")
    ahead, behind = (int(n) for n in counts.stdout.split()[:2])
    if behind == 0:
        return UpdateResult(CURRENT, "Chrysa is up to date.", current_version)

    shown = run("show", f"{target}:chrysa/__init__.py")
    new_version = version_in(shown.stdout) if shown.returncode == 0 else None
    label = f"Chrysa {new_version}" if new_version and new_version != current_version else "A newer Chrysa"
    if ahead:
        return UpdateResult(
            BLOCKED, f"{label} is available, but this copy has {ahead} local commit(s), so it was not updated "
            "automatically. Run `git pull` yourself.", current_version, new_version,
        )
    dirty = run("status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty:
        return UpdateResult(
            BLOCKED, f"{label} is available, but files in the Chrysa folder were edited, so it was not updated "
            "automatically. Commit or stash your changes, then run `git pull`.", current_version, new_version,
        )
    if not apply:
        return UpdateResult(
            AVAILABLE, f"{label} is available ({behind} new change{'s' if behind != 1 else ''}).",
            current_version, new_version,
        )
    before = run("rev-parse", "HEAD").stdout.strip()
    merged = git(root, "merge", "--ff-only", target, timeout=120.0)  # never interrupted half-way
    if merged.returncode != 0:
        detail = (merged.stderr or merged.stdout).strip().splitlines()[-1:] or ["unknown error"]
        return UpdateResult(FAILED, f"Update failed: {detail[0]}", current_version, new_version)
    changed = run("diff", "--name-only", before, "HEAD").stdout.split()
    if "requirements.txt" in changed:  # the Windows shortcut starts Chrysa without run.sh, so do its pip step here
        _install_requirements(root)
    return UpdateResult(
        UPDATED, f"{label} was installed ({behind} change{'s' if behind != 1 else ''}). "
        "Restart Chrysa to start using it.", current_version, new_version,
    )


def _install_requirements(root: Path) -> None:
    """Bring the virtual environment up to the updated requirements.txt (best effort; run.sh retries)."""
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                        "-r", str(root / "requirements.txt")], capture_output=True, timeout=900,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def restart_command(root: Path = APP_ROOT) -> list[str]:
    """How to start Chrysa again after an update: through run.sh where it can run (it refreshes the virtual
    environment and rebuilds Somnium's engine), otherwise the same Python without a console window."""
    if sys.platform != "win32" and (root / "run.sh").is_file():
        return ["bash", str(root / "run.sh"), "--skip-system-deps"]
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    return [str(windowless if windowless.is_file() else python), "-m", "chrysa"]


# --------------------------------------------------------------------------- yt-dlp

_RELEASE_TAG = re.compile(r"^\d{4}\.\d{2}\.\d{2}(?:\.\d+)?$")


def ytdlp_version(root: Path) -> str | None:
    try:
        return version_in((root / "yt_dlp" / "version.py").read_text(encoding="utf-8"))
    except OSError:
        return None


def _release_day(tag: str) -> str:
    return "-".join(tag.split(".")[:3])  # 2026.12.06(.1) -> 2026-12-06


def update_ytdlp(
    root: Path | None, default_dir: Path | None = None, should_stop: StopFn = lambda: False, git: GitFn = run_git,
) -> UpdateResult:
    """Keep Veil's yt-dlp checkout on yt-dlp's newest release. Never raises.

    *root* is the checkout in use (None when there is none; then a fresh copy is cloned into *default_dir*).
    A checkout already at or past the newest release (a ``master`` clone newer than it) is left alone, and
    one with local edits is never touched.
    """
    def run(where: Path, *args: str, timeout: float = 60.0):
        return git(where, *args, timeout=timeout, should_stop=should_stop)

    try:
        if root is None:
            if default_dir is None or default_dir.exists():
                return UpdateResult(FAILED, "yt-dlp is missing and there is nowhere to put it.", "", None)
            tags = _release_tags(run, default_dir.parent, YTDLP_REPO)
            branch = ["--branch", tags[-1]] if tags else []
            cloned = run(default_dir.parent, "clone", "--quiet", "--depth", "1", *branch, YTDLP_REPO,
                         str(default_dir), timeout=300.0)
            if cloned.returncode != 0:
                return UpdateResult(OFFLINE, "Could not download yt-dlp.", "", None)
            new = ytdlp_version(default_dir)
            return UpdateResult(UPDATED, f"yt-dlp {new or ''} was installed for Paste Link.".replace("  ", " "), "", new)

        old = ytdlp_version(root) or ""
        if not (root / ".git").exists():
            return UpdateResult(BLOCKED, f"yt-dlp at {root} is not a git checkout, so it is not updated.", old)
        tags = _release_tags(run, root, "origin")
        if not tags:
            return UpdateResult(OFFLINE, "Could not reach GitHub to check yt-dlp.", old)
        latest = tags[-1]
        stamp = run(root, "log", "-1", "--format=%cs").stdout.strip()  # committer date, YYYY-MM-DD
        if stamp and stamp >= _release_day(latest):
            return UpdateResult(CURRENT, f"yt-dlp {old} is current.", old)
        if run(root, "status", "--porcelain", "--untracked-files=no").stdout.strip():
            return UpdateResult(BLOCKED, f"yt-dlp {latest} is out, but files in {root} were edited, so it was "
                                "not updated.", old, latest)
        shallow = run(root, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
        depth = ["--depth", "1"] if shallow else []  # a full clone stays full, so it can fast-forward
        fetched = run(root, "fetch", "--quiet", *depth, "origin", f"refs/tags/{latest}:refs/tags/{latest}",
                      timeout=300.0)
        if fetched.returncode != 0:
            return UpdateResult(OFFLINE, "Could not download the new yt-dlp.", old, latest)
        on_branch = run(root, "symbolic-ref", "--quiet", "HEAD").returncode == 0
        moved = run(root, "merge", "--ff-only", "--quiet", latest, timeout=120.0) if on_branch else None
        if moved is None or moved.returncode != 0:  # a shallow or detached checkout: go straight to the release
            moved = run(root, "checkout", "--quiet", "--detach", latest, timeout=120.0)
        if moved.returncode != 0:
            detail = (moved.stderr or moved.stdout).strip().splitlines()[-1:] or ["unknown error"]
            return UpdateResult(FAILED, f"yt-dlp update failed: {detail[0]}", old, latest)
        new = ytdlp_version(root) or latest
        return UpdateResult(UPDATED, f"yt-dlp was updated from {old or 'an older version'} to {new}.", old, new)
    except FileNotFoundError:
        return UpdateResult(FAILED, "Could not find git, so yt-dlp cannot be updated.", "")
    except Exception as error:
        return _unreachable(error, "")


def _release_tags(run, where: Path, remote: str) -> list[str]:
    """yt-dlp's release tags (``2026.12.06``), oldest first; empty when the remote cannot be reached."""
    listed = run(where, "ls-remote", "--tags", "--refs", remote)
    if listed.returncode != 0:
        return []
    tags = [line.rsplit("/", 1)[-1] for line in listed.stdout.splitlines()]
    return sorted((tag for tag in tags if _RELEASE_TAG.match(tag)), key=parse_version)
