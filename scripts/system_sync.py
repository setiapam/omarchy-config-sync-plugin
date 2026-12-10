#!/usr/bin/env python3
"""Config outside Omarchy's own tree, for Omarchy Config Sync.

Two tiers, both tracked in the linked repo:

  system/manifest.json          files (absolute paths) and user_files (~/ paths)
  system/<path without />       root-owned copies (/etc, /usr/local/bin, ...)
  home/<path after ~/>          user copies (~/.config/..., ~/.local/bin/...)

Root files are written with a privileged step: sudo -n when that works without
a password, else pkexec when a polkit agent answers, else Omarchy's floating
terminal where sudo asks for the password. Contents travel base64-encoded inside
the root script, so the root step never reads a file the user could still change.
User files are written directly, then their systemd --user units are enabled.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_sync as cs  # noqa: E402

MANIFEST_REL = "system/manifest.json"
MANIFEST_FORMAT = "omarchy-config-system"
MANIFEST_VERSION = 2
ROOT_ENV = "OMARCHY_CONFIG_SYNC_SYSTEM_ROOT"
ALLOWED_ROOT_PREFIXES = ("/etc/", "/usr/local/bin/", "/usr/local/sbin/")
DENIED_ROOT_RE = re.compile(
    r"^/etc/("
    r"openfortivpn/|ssh/ssh_host_|pacman\.d/gnupg/|"
    r"shadow$|gshadow$|passwd$|group$|subuid$|subgid$|sudoers(\.d/|$)|machine-id$"
    r")"
)
DENIED_USER_RE = re.compile(
    r"^~/("
    r"\.ssh/|\.gnupg/|\.aws/|\.kube/|\.netrc$|\.git-credentials$|\.env$|"
    r"\.config/openfortivpn/|\.config/gh/|\.config/rclone/|\.config/Bitwarden|"
    r"\.config/chromium/|\.config/BraveSoftware/|\.config/google-chrome/"
    r")"
)
DENIED_NAME_RE = re.compile(r"(^|/)(id_[^/]*|[^/]*\.(pem|key|p12)|\.env[^/]*)$")
ROOT_PATH_RE = re.compile(r"^/[A-Za-z0-9._@+/-]+$")
USER_PATH_RE = re.compile(r"^~/[A-Za-z0-9._@+/-]+$")
MODE_RE = re.compile(r"^0[0-7]{3}$")
UNIT_RE = re.compile(r"^[A-Za-z0-9@._-]+\.(service|socket|timer)$")
SECRET_RE = re.compile(r"^\s*(password|passwd|secret|token|api[_-]?key)\s*[=:]\s*\S", re.IGNORECASE | re.MULTILINE)
MAX_SCRIPT_BYTES = 512 * 1024
MAX_DIR_FILES = 500
DIR_SKIP_NAMES = {".git", "__pycache__", "node_modules", ".cache"}
UNREADABLE = "unreadable"
PKEXEC_CANCELLED = 126


def system_root() -> Path:
    return Path(os.environ.get(ROOT_ENV) or "/")


def validate_root(abs_path: str) -> str:
    if not isinstance(abs_path, str) or not ROOT_PATH_RE.match(abs_path):
        raise cs.SyncError(f"Not a plain absolute path: {abs_path!r}")
    if ".." in abs_path.split("/") or "//" in abs_path:
        raise cs.SyncError(f"Path must not contain '..' or '//': {abs_path}")
    if not abs_path.startswith(ALLOWED_ROOT_PREFIXES):
        raise cs.SyncError(f"Root sync only covers {', '.join(ALLOWED_ROOT_PREFIXES)}: {abs_path}")
    if DENIED_ROOT_RE.match(abs_path):
        raise cs.SyncError(f"Refusing to sync {abs_path}: root-only or secret material")
    return abs_path


def validate_user(path: str) -> str:
    if not isinstance(path, str) or not USER_PATH_RE.match(path):
        raise cs.SyncError(f"Not a plain ~/ path: {path!r}")
    if ".." in path.split("/") or "//" in path:
        raise cs.SyncError(f"Path must not contain '..' or '//': {path}")
    if DENIED_USER_RE.match(path) or DENIED_NAME_RE.search(path):
        raise cs.SyncError(f"Refusing to sync {path}: credentials or keys")
    return path


def validate_entry(path: str) -> tuple[str, str]:
    if path.startswith("~/"):
        return "user", validate_user(path)
    return "root", validate_root(path)


def default_mode(scope: str, abs_path: str, src_mode: int | None = None) -> str:
    if src_mode is not None and src_mode & 0o111:
        return "0755"
    if scope == "root" and abs_path.startswith(("/usr/local/bin/", "/usr/local/sbin/")):
        return "0755"
    if abs_path.endswith(".sh"):
        return "0755"
    return "0644"


def repo_path(repo: Path, scope: str, path: str) -> Path:
    if scope == "root":
        return repo / "system" / path[1:]
    return repo / "home" / path[2:]


def local_path(ctx: cs.Context, scope: str, path: str) -> Path:
    if scope == "root":
        return system_root() / path[1:]
    return ctx.home / path[2:]


def load_manifest(repo: Path) -> dict[str, Any]:
    path = repo / MANIFEST_REL
    if not path.is_file():
        return {
            "format": MANIFEST_FORMAT, "version": MANIFEST_VERSION,
            "files": [], "user_files": [],
            "enable": [], "restart": [], "user_enable": [], "user_restart": [],
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != MANIFEST_FORMAT:
        raise cs.SyncError(f"{MANIFEST_REL} is not an Omarchy system manifest")
    out: dict[str, Any] = {"format": MANIFEST_FORMAT, "version": MANIFEST_VERSION}
    for key, validator in (("files", "root"), ("user_files", "user")):
        rows = []
        for entry in data.get(key, []):
            raw = entry.get("path", "")
            scope, normalized = validate_entry(raw)
            if scope != validator:
                raise cs.SyncError(f"{raw} belongs in {'files' if scope == 'root' else 'user_files'}")
            mode = entry.get("mode", "0644")
            if not MODE_RE.match(mode):
                raise cs.SyncError(f"Bad mode for {normalized}: {mode}")
            rows.append({"path": normalized, "mode": mode, "scope": scope})
        out[key] = sorted(rows, key=lambda row: row["path"])
    for key in ("enable", "restart", "user_enable", "user_restart"):
        names = data.get(key, [])
        for name in names:
            if not isinstance(name, str) or not UNIT_RE.match(name):
                raise cs.SyncError(f"Not a systemd unit name: {name!r}")
        out[key] = list(names)
    return out


def all_entries(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return list(manifest["files"]) + list(manifest["user_files"])


def write_manifest(repo: Path, manifest: dict[str, Any]) -> None:
    path = repo / MANIFEST_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "format": MANIFEST_FORMAT,
        "version": MANIFEST_VERSION,
        "files": [{"path": e["path"], "mode": e["mode"]} for e in manifest["files"]],
        "user_files": [{"path": e["path"], "mode": e["mode"]} for e in manifest["user_files"]],
        "enable": manifest["enable"],
        "restart": manifest["restart"],
        "user_enable": manifest["user_enable"],
        "user_restart": manifest["user_restart"],
    }
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def read_local(path: Path) -> bytes | None | str:
    if path.is_symlink():
        raise cs.SyncError(f"Refusing to read symlink: {path}")
    if not path.exists():
        return None
    if not path.is_file():
        raise cs.SyncError(f"Not a regular file: {path}")
    try:
        if path.stat().st_size > cs.MAX_SYNC_FILE_BYTES:
            raise cs.SyncError(f"Refusing oversized file: {path}")
        return path.read_bytes()
    except PermissionError:
        return UNREADABLE


def check_no_secrets(data: bytes, label: str) -> None:
    text = data.decode("utf-8", errors="replace")
    if SECRET_RE.search(text) or "PRIVATE KEY-----" in text:
        raise cs.SyncError(
            f"Refusing {label}: it looks like it holds a password or key. "
            "Keep secrets out of the config repo."
        )


def resolve_repo(ctx: cs.Context, raw: str | None) -> Path:
    if raw:
        repo = Path(raw).expanduser().resolve()
        if not (repo / ".git").exists():
            raise cs.SyncError(f"Not a git checkout: {repo}")
        return repo
    return cs.configured_repo(ctx)


def status(ctx: cs.Context, repo: Path) -> dict[str, Any]:
    manifest = load_manifest(repo)
    rows = []
    for entry in all_entries(manifest):
        local = read_local(local_path(ctx, entry["scope"], entry["path"]))
        stored = repo_path(repo, entry["scope"], entry["path"])
        stored_data = stored.read_bytes() if stored.is_file() else None
        if local == UNREADABLE:
            state = UNREADABLE
        elif local is None and stored_data is None:
            state = "missing"
        elif local is None:
            state = "incoming"
        elif stored_data is None:
            state = "outgoing"
        elif local == stored_data:
            state = "same"
        else:
            state = "differs"
        rows.append({"path": entry["path"], "scope": entry["scope"], "mode": entry["mode"], "status": state})
    return cs.ok({
        "repo": str(repo),
        "root": str(system_root()),
        "files": rows,
        "enable": manifest["enable"],
        "restart": manifest["restart"],
        "user_enable": manifest["user_enable"],
        "user_restart": manifest["user_restart"],
    })


def add_path(ctx: cs.Context, repo: Path, raw: str, mode: str | None) -> dict[str, Any]:
    scope, path = validate_entry(raw)
    manifest = load_manifest(repo)
    key = "files" if scope == "root" else "user_files"
    if any(entry["path"] == path for entry in all_entries(manifest)):
        return cs.ok({"added": False, "path": path, "note": "already tracked"})
    src = local_path(ctx, scope, path)
    src_mode = src.stat().st_mode if src.is_file() and not src.is_symlink() else None
    chosen = mode or default_mode(scope, path, src_mode)
    if not MODE_RE.match(chosen):
        raise cs.SyncError(f"Bad mode: {chosen}")
    manifest[key].append({"path": path, "mode": chosen, "scope": scope})
    manifest[key].sort(key=lambda row: row["path"])
    write_manifest(repo, manifest)
    return cs.ok({"added": True, "path": path, "scope": scope, "mode": chosen})


def add_dir(ctx: cs.Context, repo: Path, raw: str) -> dict[str, Any]:
    scope, base = validate_entry(raw)
    if scope != "user":
        raise cs.SyncError("add-dir is for ~/ directories; add root files one by one with add")
    root = local_path(ctx, scope, base)
    if not root.is_dir() or root.is_symlink():
        raise cs.SyncError(f"Not a directory: {base}")
    manifest = load_manifest(repo)
    tracked = {e["path"] for e in all_entries(manifest)}
    added = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in DIR_SKIP_NAMES)
        for name in sorted(filenames):
            if cs.is_skipped_file(name) or cs.SKIP_NAME_RE.search(name):
                continue
            file_path = Path(dirpath) / name
            if file_path.is_symlink() or not file_path.is_file():
                continue
            rel = file_path.relative_to(ctx.home).as_posix()
            entry_path = "~/" + rel
            try:
                validate_user(entry_path)
            except cs.SyncError:
                continue
            if entry_path in tracked:
                continue
            mode = default_mode("user", entry_path, file_path.stat().st_mode)
            manifest["user_files"].append({"path": entry_path, "mode": mode, "scope": "user"})
            tracked.add(entry_path)
            added.append(entry_path)
            if len(added) > MAX_DIR_FILES:
                raise cs.SyncError(f"{base} holds more than {MAX_DIR_FILES} files; add a smaller folder")
    manifest["user_files"].sort(key=lambda row: row["path"])
    write_manifest(repo, manifest)
    return cs.ok({"added": added})


def publish(ctx: cs.Context, repo: Path, dry_run: bool) -> dict[str, Any]:
    manifest = load_manifest(repo)
    copied, skipped = [], []
    for entry in all_entries(manifest):
        path, scope = entry["path"], entry["scope"]
        data = read_local(local_path(ctx, scope, path))
        if data is None:
            skipped.append({"path": path, "reason": "not on this machine"})
            continue
        if data == UNREADABLE:
            skipped.append({"path": path, "reason": "not readable by this user (root-only)"})
            continue
        check_no_secrets(data, path)
        dst = repo_path(repo, scope, path)
        if dst.is_file() and dst.read_bytes() == data:
            continue
        copied.append(path)
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
    if copied and not dry_run:
        existing = [d for d in ("system", "home") if (repo / d).exists()]
        cs.run_git(repo, ["add", *existing], check=True)
        host = socket.gethostname()
        cs.run_git(repo, [
            "-c", f"user.name=Omarchy Sync ({host})",
            "-c", "user.email=omarchy-sync@localhost",
            "commit", "-m", f"Update config from {host}",
        ], check=True)
        if cs.run_git(repo, ["remote", "get-url", "origin"]).returncode == 0:
            cs.run_git(repo, ["push", "origin", "HEAD"], timeout=cs.PUSH_TIMEOUT, check=True)
    return cs.ok({"dry_run": dry_run, "copied": copied, "skipped": skipped})


def pull(repo: Path) -> str | None:
    if cs.run_git(repo, ["remote", "get-url", "origin"]).returncode != 0:
        return None
    result = cs.run_git(repo, ["pull", "--ff-only"], timeout=cs.FETCH_TIMEOUT)
    return None if result.returncode == 0 else (result.stderr or result.stdout).strip()


def build_script(ops: list[dict[str, Any]], enable: list[str], restart: list[str]) -> str:
    lines = ["set -eu", 'tmp=$(mktemp -d)', "trap 'rm -rf \"$tmp\"' EXIT"]
    for index, op in enumerate(ops):
        dst = op["path"]
        blob = base64.b64encode(op["data"]).decode("ascii")
        lines.append(f"if [ -L {shlex.quote(dst)} ]; then echo 'refusing symlink {dst}' >&2; exit 1; fi")
        lines.append(f"mkdir -p {shlex.quote(os.path.dirname(dst))}")
        lines.append(f"printf '%s' {shlex.quote(blob)} | base64 -d > \"$tmp/f{index}\"")
        lines.append(f"install -m {op['mode']} -o root -g root \"$tmp/f{index}\" {shlex.quote(dst)}")
    if ops:
        lines.append("systemctl daemon-reload")
    for unit in restart:
        lines.append(f"systemctl try-restart {shlex.quote(unit)} || true")
    for unit in enable:
        lines.append(f"systemctl enable --now {shlex.quote(unit)}")
    return "\n".join(lines) + "\n"


def sudo_passwordless() -> bool:
    if not shutil.which("sudo"):
        return False
    return subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode == 0


def run_as_root(ctx: cs.Context, script: str) -> dict[str, Any]:
    if len(script.encode("utf-8")) > MAX_SCRIPT_BYTES:
        raise cs.SyncError("System changes are too large for one privileged step.")
    if sudo_passwordless():
        result = subprocess.run(["sudo", "-n", "/bin/sh", "-c", script], timeout=600, check=False)
        if result.returncode == 0:
            return cs.ok({"via": "sudo"})
        return cs.fail(f"Privileged step failed (exit {result.returncode}).")
    pkexec_note = None
    if shutil.which("pkexec") and (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        result = subprocess.run(
            ["pkexec", "/bin/sh", "-c", script], capture_output=True, text=True, timeout=600, check=False
        )
        if result.returncode == 0:
            return cs.ok({"via": "pkexec"})
        if result.returncode == PKEXEC_CANCELLED:
            return cs.fail("Authentication was cancelled; nothing was changed.")
        pkexec_note = (result.stderr or "").strip() or f"pkexec exit {result.returncode}"
    script_path = ctx.state_dir / "system-apply.sh"
    ctx.state_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(script_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(script)
    command = f"sudo /bin/sh {shlex.quote(str(script_path))}"
    if cs.launch_omarchy_terminal(command):
        return cs.ok({"via": "terminal", "pkexec": pkexec_note,
                      "note": "Enter your password in the terminal that opened."})
    return cs.fail(
        "Root step needs a password and no prompt is available. "
        f"Run this in a terminal: {command}",
        command=command, pkexec=pkexec_note,
    )


def write_user_file(dst: Path, data: bytes, mode: str) -> None:
    if dst.is_symlink():
        raise cs.SyncError(f"Refusing to write through symlink: {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".omarchy-sync-tmp")
    tmp.write_bytes(data)
    tmp.chmod(int(mode, 8))
    os.replace(tmp, dst)


def user_units(manifest: dict[str, Any]) -> list[list[str]]:
    cmds = [["systemctl", "--user", "daemon-reload"]]
    cmds += [["systemctl", "--user", "enable", "--now", unit] for unit in manifest["user_enable"]]
    cmds += [["systemctl", "--user", "try-restart", unit] for unit in manifest["user_restart"]]
    return cmds


def apply(ctx: cs.Context, repo: Path, dry_run: bool) -> dict[str, Any]:
    pull_error = None if dry_run else pull(repo)
    manifest = load_manifest(repo)
    root_ops, user_ops = [], []
    for entry in all_entries(manifest):
        path, scope = entry["path"], entry["scope"]
        stored = repo_path(repo, scope, path)
        if not stored.is_file():
            continue
        data = stored.read_bytes()
        check_no_secrets(data, path)
        if read_local(local_path(ctx, scope, path)) == data:
            continue
        op = {"path": path, "mode": entry["mode"], "data": data}
        (root_ops if scope == "root" else user_ops).append(op)
    if not root_ops and not user_ops:
        return cs.ok({"changed": [], "pull_error": pull_error, "note": "nothing to apply"})
    changed = [op["path"] for op in root_ops + user_ops]
    if dry_run:
        script = build_script(root_ops, manifest["enable"], manifest["restart"]) if root_ops else ""
        return cs.ok({"dry_run": True, "changed": changed, "script": script, "pull_error": pull_error})
    result: dict[str, Any] = {"changed": changed, "pull_error": pull_error}
    if root_ops:
        if system_root() == Path("/"):
            result.update(run_as_root(ctx, build_script(root_ops, manifest["enable"], manifest["restart"])))
        else:
            for op in root_ops:
                write_user_file(system_root() / op["path"][1:], op["data"], op["mode"])
            result["via"] = "test-root"
    for op in user_ops:
        write_user_file(ctx.home / op["path"][2:], op["data"], op["mode"])
    if user_ops and system_root() == Path("/"):
        errors = []
        for cmd in user_units(manifest):
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0 and not (cmd[2] == "try-restart"):
                errors.append({"cmd": " ".join(cmd), "error": (proc.stderr or proc.stdout).strip()})
        result["user_units_errors"] = errors
    result.setdefault("ok", True)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Omarchy Config Sync: system and user files")
    parser.add_argument("--repo", default=None, help="config repo path (default: the linked repo)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    add_p = sub.add_parser("add")
    add_p.add_argument("path")
    add_p.add_argument("--mode", default=None)
    add_dir_p = sub.add_parser("add-dir")
    add_dir_p.add_argument("path")
    pub = sub.add_parser("publish")
    pub.add_argument("--dry-run", action="store_true")
    app = sub.add_parser("apply")
    app.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    ctx = cs.Context.from_env()
    try:
        repo = resolve_repo(ctx, args.repo)
        if args.command == "status":
            result = status(ctx, repo)
        elif args.command == "add":
            result = add_path(ctx, repo, args.path, args.mode)
        elif args.command == "add-dir":
            result = add_dir(ctx, repo, args.path)
        elif args.command == "publish":
            result = publish(ctx, repo, args.dry_run)
        else:
            result = apply(ctx, repo, args.dry_run)
    except cs.SyncError as exc:
        result = cs.fail(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
