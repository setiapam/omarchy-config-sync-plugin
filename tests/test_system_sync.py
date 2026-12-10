from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import config_sync as cs  # noqa: E402
import system_sync as ss  # noqa: E402


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


class SystemSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="system-sync-test-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "sysroot"
        self.root.mkdir()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.saved = {k: os.environ.get(k) for k in (ss.ROOT_ENV, "HOME", "XDG_DATA_HOME")}
        os.environ[ss.ROOT_ENV] = str(self.root)
        os.environ["HOME"] = str(self.home)
        os.environ["XDG_DATA_HOME"] = str(self.tmp / "share")
        self.ctx = cs.Context.from_env()
        self.ctx.state_dir.mkdir(parents=True, exist_ok=True)
        cs.save_state(self.ctx, {"clone_path": str(self.repo)})

    def tearDown(self) -> None:
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def put_root(self, abs_path: str, text: str, mode: int = 0o644) -> None:
        dst = self.root / abs_path[1:]
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text)
        dst.chmod(mode)

    def put_user(self, rel: str, text: str, mode: int = 0o644) -> None:
        dst = self.home / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text)
        dst.chmod(mode)

    def test_root_paths_rejected_and_accepted(self) -> None:
        for bad in ["/home/example/.ssh/config", "/etc/../root/x", "/etc//x", "relative", "/etc/x y",
                    "/etc/openfortivpn/config", "/etc/ssh/ssh_host_ed25519_key", "/etc/shadow"]:
            with self.assertRaises(cs.SyncError, msg=bad):
                ss.validate_root(bad)
        for good in ["/etc/systemd/resolved.conf.d/fallback-dns.conf", "/usr/local/bin/route-sync"]:
            self.assertEqual(ss.validate_root(good), good)

    def test_user_paths_rejected_and_accepted(self) -> None:
        for bad in ["~/.ssh/id_ed25519", "~/.ssh/config", "~/.config/openfortivpn/config",
                    "~/.local/bin/../x", "~/.config/app/id_rsa", "~/.config/app/cert.pem", "~/.env"]:
            with self.assertRaises(cs.SyncError, msg=bad):
                ss.validate_user(bad)
        for good in ["~/.config/systemd/user/wayvnc.service", "~/.local/bin/wayvnc-autowake"]:
            self.assertEqual(ss.validate_user(good), good)

    def test_secret_content_is_refused(self) -> None:
        with self.assertRaises(cs.SyncError):
            ss.check_no_secrets(b"[vpn]\npassword=hunter2\n", "x")
        with self.assertRaises(cs.SyncError):
            ss.check_no_secrets(b"-----BEGIN OPENSSH PRIVATE KEY-----\n", "x")
        ss.check_no_secrets(b"FallbackDNS=1.1.1.1 8.8.8.8\n", "x")

    def test_publish_root_and_user_files(self) -> None:
        self.put_root("/etc/systemd/resolved.conf.d/fallback-dns.conf", "[Resolve]\nFallbackDNS=1.1.1.1\n")
        self.put_user(".local/bin/wayvnc-autowake", "#!/bin/sh\necho hi\n", 0o755)
        ss.add_path(self.ctx, self.repo, "/etc/systemd/resolved.conf.d/fallback-dns.conf", None)
        ss.add_path(self.ctx, self.repo, "~/.local/bin/wayvnc-autowake", None)
        result = ss.publish(self.ctx, self.repo, dry_run=False)
        self.assertTrue(result["ok"])
        self.assertEqual(
            sorted(result["copied"]),
            ["/etc/systemd/resolved.conf.d/fallback-dns.conf", "~/.local/bin/wayvnc-autowake"],
        )
        self.assertEqual(
            (self.repo / "system/etc/systemd/resolved.conf.d/fallback-dns.conf").read_text(),
            "[Resolve]\nFallbackDNS=1.1.1.1\n",
        )
        self.assertTrue((self.repo / "home/.local/bin/wayvnc-autowake").is_file())
        self.assertEqual(ss.load_manifest(self.repo)["user_files"][0]["mode"], "0755")

    def test_add_dir_collects_files_and_skips_git(self) -> None:
        self.put_user(".config/nvim/init.lua", "vim.o.number = true\n")
        self.put_user(".config/nvim/lua/config/keymaps.lua", "-- keys\n")
        self.put_user(".config/nvim/.git/HEAD", "ref\n")
        result = ss.add_dir(self.ctx, self.repo, "~/.config/nvim")
        self.assertEqual(
            sorted(result["added"]),
            ["~/.config/nvim/init.lua", "~/.config/nvim/lua/config/keymaps.lua"],
        )

    def test_add_dir_refuses_root_paths(self) -> None:
        with self.assertRaises(cs.SyncError):
            ss.add_dir(self.ctx, self.repo, "/etc/systemd")

    def test_status_reports_scope_and_state(self) -> None:
        self.put_root("/etc/ppp/ip-up.d/zz.sh", "#!/bin/sh\necho new\n", 0o755)
        ss.add_path(self.ctx, self.repo, "/etc/ppp/ip-up.d/zz.sh", None)
        stored = self.repo / "system/etc/ppp/ip-up.d/zz.sh"
        stored.parent.mkdir(parents=True)
        stored.write_text("#!/bin/sh\necho old\n")
        ss.add_path(self.ctx, self.repo, "~/.config/missing.conf", "0644")
        rows = {r["path"]: r["status"] for r in ss.status(self.ctx, self.repo)["files"]}
        self.assertEqual(rows["/etc/ppp/ip-up.d/zz.sh"], "differs")
        self.assertEqual(rows["~/.config/missing.conf"], "missing")

    def test_apply_writes_root_in_test_root_and_user_files_in_home(self) -> None:
        manifest = {
            "format": ss.MANIFEST_FORMAT, "version": 2,
            "files": [{"path": "/usr/local/bin/route-sync", "mode": "0755"}],
            "user_files": [{"path": "~/.local/bin/helper", "mode": "0755"}],
            "enable": [], "restart": [], "user_enable": [], "user_restart": [],
        }
        ss.write_manifest(self.repo, {**manifest, "files": [dict(f, scope="root") for f in manifest["files"]],
                                      "user_files": [dict(f, scope="user") for f in manifest["user_files"]]})
        (self.repo / "system/usr/local/bin").mkdir(parents=True)
        (self.repo / "system/usr/local/bin/route-sync").write_text("#!/bin/sh\necho ok\n")
        (self.repo / "home/.local/bin").mkdir(parents=True)
        (self.repo / "home/.local/bin/helper").write_text("#!/bin/sh\necho help\n")
        result = ss.apply(self.ctx, self.repo, dry_run=False)
        self.assertTrue(result["ok"], result)
        dst = self.root / "usr/local/bin/route-sync"
        self.assertEqual(dst.read_text(), "#!/bin/sh\necho ok\n")
        self.assertEqual(dst.stat().st_mode & 0o777, 0o755)
        helper = self.home / ".local/bin/helper"
        self.assertEqual(helper.read_text(), "#!/bin/sh\necho help\n")
        self.assertEqual(helper.stat().st_mode & 0o777, 0o755)

    def test_dry_run_builds_root_script_without_writing(self) -> None:
        manifest = {
            "format": ss.MANIFEST_FORMAT, "version": 2,
            "files": [{"path": "/etc/modprobe.d/hid_apple.conf", "mode": "0644"}],
            "user_files": [],
            "enable": ["bps-tailscale-route-sync.service"],
            "restart": ["systemd-resolved.service"],
            "user_enable": [], "user_restart": [],
        }
        stored = self.repo / "system/etc/modprobe.d/hid_apple.conf"
        stored.parent.mkdir(parents=True)
        stored.write_text("options hid_apple fnmode=2\n")
        ss.write_manifest(self.repo, {**manifest, "files": [dict(f, scope="root") for f in manifest["files"]],
                                      "user_files": []})
        result = ss.apply(self.ctx, self.repo, dry_run=True)
        script = result["script"]
        self.assertIn("install -m 0644 -o root -g root", script)
        self.assertIn("systemctl enable --now bps-tailscale-route-sync.service", script)
        self.assertIn("systemctl try-restart systemd-resolved.service", script)
        self.assertFalse((self.root / "etc/modprobe.d/hid_apple.conf").exists())

    def test_manifest_rejects_bad_unit_and_bad_scope(self) -> None:
        ss.write_manifest(self.repo, {"files": [], "user_files": [], "enable": ["x; rm -rf /"], "restart": [],
                                      "user_enable": [], "user_restart": []})
        with self.assertRaises(cs.SyncError):
            ss.load_manifest(self.repo)
        bad = {"files": [{"path": "~/.ssh/config", "mode": "0644", "scope": "root"}], "user_files": [],
               "enable": [], "restart": [], "user_enable": [], "user_restart": []}
        ss.write_manifest(self.repo, bad)
        with self.assertRaises(cs.SyncError):
            ss.load_manifest(self.repo)

    def test_repo_with_only_system_manifest_is_a_valid_config_repo(self) -> None:
        self.assertFalse(cs.validate_repo(self.repo)["valid"])
        ss.write_manifest(self.repo, {"files": [], "user_files": [], "enable": [], "restart": [],
                                      "user_enable": [], "user_restart": []})
        result = cs.validate_repo(self.repo)
        self.assertTrue(result["valid"], result)
        self.assertIn("system files manifest", result["reasons"])

    def test_repo_flag_rejects_non_git_dir(self) -> None:
        with self.assertRaises(cs.SyncError):
            ss.resolve_repo(self.ctx, str(self.tmp / "not-a-repo"))

    def test_root_step_falls_back_to_terminal_when_no_polkit_agent(self) -> None:
        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ["sudo", "-n", "true"]:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            if cmd[0] == "pkexec":
                return subprocess.CompletedProcess(cmd, 127, "", "No authentication agent found")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}), \
                patch("system_sync.shutil.which", return_value="/usr/bin/x"), \
                patch("system_sync.subprocess.run", side_effect=fake_run), \
                patch("config_sync.launch_omarchy_terminal", return_value=True):
            result = ss.run_as_root(self.ctx, "true\n")
        self.assertTrue(result["ok"])
        self.assertEqual(result["via"], "terminal")
        self.assertIn("No authentication agent", result["pkexec"])

    def test_root_step_reports_cancel_without_terminal(self) -> None:
        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ["sudo", "-n", "true"]:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            if cmd[0] == "pkexec":
                return subprocess.CompletedProcess(cmd, 126, "", "dismissed")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}), \
                patch("system_sync.shutil.which", return_value="/usr/bin/x"), \
                patch("system_sync.subprocess.run", side_effect=fake_run), \
                patch("config_sync.launch_omarchy_terminal") as launcher:
            result = ss.run_as_root(self.ctx, "true\n")
        self.assertFalse(result["ok"])
        launcher.assert_not_called()


if __name__ == "__main__":
    unittest.main()
