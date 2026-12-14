"""Offline end-to-end tests for scripts/publish.sh against local bare AUR remotes."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class PublishScriptTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.remotes = self.root / "remotes"
        self.remotes.mkdir()
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        (self.checkout / ".gitignore").write_bytes(
            (SCRIPTS.parent / ".gitignore").read_bytes()
        )
        self.git(self.checkout, "init", "--quiet")
        self.git(self.checkout, "add", ".gitignore")
        self.commit(self.checkout, "Initial repo")

    def git_env(self, *, extra_env: dict[str, str] | None = None):
        env = {
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.file://{self.remotes}/.insteadOf",
            "GIT_CONFIG_VALUE_0": "ssh://aur@aur.archlinux.org/",
        }
        if extra_env:
            env.update(extra_env)
        return env

    def git(self, cwd: Path, *args: str):
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=self.git_env(),
            check=True,
            capture_output=True,
            text=True,
        )

    def commit(self, cwd: Path, message: str):
        self.git(
            cwd,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "--quiet",
            "--message",
            message,
        )

    def create_remote(self, name: str) -> Path:
        remote = self.remotes / f"{name}.git"
        self.git(
            self.remotes,
            "init",
            "--quiet",
            "--bare",
            "--initial-branch=master",
            str(remote),
        )
        return remote

    def write_package(
        self,
        root: Path,
        name: str,
        pkgver: str,
        pkgrel: str = "1",
        *,
        epoch: str | None = None,
        extra: dict[str, str] | None = None,
        track: bool = True,
    ):
        pkg = root / "packages" / name if root == self.checkout else root
        pkg.mkdir(parents=True, exist_ok=True)
        epoch_line = f"\tepoch = {epoch}\n" if epoch else ""
        (pkg / "PKGBUILD").write_text(
            f"pkgname={name}\npkgver={pkgver}\npkgrel={pkgrel}\n"
        )
        (pkg / ".SRCINFO").write_text(
            f"pkgbase = {name}\n{epoch_line}\tpkgver = {pkgver}\n\tpkgrel = {pkgrel}\n\n"
        )
        for rel, content in (extra or {}).items():
            path = pkg / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        if track and root == self.checkout:
            self.git(self.checkout, "add", f"packages/{name}")
            self.commit(self.checkout, f"Update {name}")

    def publish(self, name: str, *, extra_env: dict[str, str] | None = None):
        return subprocess.run(
            ["bash", str(SCRIPTS / "publish.sh"), name],
            cwd=self.checkout,
            env=self.git_env(extra_env=extra_env),
            capture_output=True,
            text=True,
        )

    def remote_files(self, remote: Path) -> dict[str, str]:
        listed = self.git(
            remote, "ls-tree", "-r", "--name-only", "master"
        ).stdout.splitlines()
        return {
            path: self.git(remote, "show", f"master:{path}").stdout for path in listed
        }

    def test_publishes_new_package_with_subdirectories_and_skips_ignored_files(self):
        remote = self.create_remote("demo")
        self.write_package(
            self.checkout,
            "demo",
            "1.0.0",
            extra={"nested/helper.sh": "#!/bin/sh\n"},
        )
        (self.checkout / "packages/demo/leftover.pkg.tar.zst").write_text("ignored")
        (self.checkout / "packages/demo/.cspellcache").write_text("ignored")

        result = self.publish("demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("demo: published 1.0.0-1 to the AUR", result.stdout)
        files = self.remote_files(remote)
        self.assertEqual(set(files), {"PKGBUILD", ".SRCINFO", "nested/helper.sh"})
        subject = self.git(remote, "log", "-1", "--format=%s", "master").stdout.strip()
        self.assertEqual(subject, "Update to 1.0.0-1")

    def test_works_with_relative_tmpdir_and_file_replaced_by_directory(self):
        remote = self.create_remote("demo")
        self.write_package(self.checkout, "demo", "1.0.0", extra={"data": "old\n"})
        # Replace tracked file with a directory containing both tracked and ignored files.
        (self.checkout / "packages/demo/data").unlink()
        data_dir = self.checkout / "packages/demo/data"
        data_dir.mkdir()
        (data_dir / "keep.txt").write_text("keep\n")
        (data_dir / ".cspellcache").write_text("skip\n")
        (self.checkout / "rel-tmp").mkdir()

        result = self.publish("demo", extra_env={"TMPDIR": "rel-tmp"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            set(self.remote_files(remote)),
            {"PKGBUILD", ".SRCINFO", "data/keep.txt"},
        )

    def test_unchanged_package_is_noop(self):
        remote = self.create_remote("demo")
        self.write_package(self.checkout, "demo", "1.0.0")
        self.assertEqual(self.publish("demo").returncode, 0)
        head_before = self.git(remote, "rev-parse", "master").stdout.strip()

        second = self.publish("demo")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("demo: AUR is up to date at 1.0.0-1", second.stdout)
        self.assertEqual(
            self.git(remote, "rev-parse", "master").stdout.strip(), head_before
        )

    def test_same_version_packaging_change_removes_deleted_files(self):
        remote = self.create_remote("demo")
        self.write_package(
            self.checkout,
            "demo",
            "1.0.0",
            extra={"demo.install": "post_install() { :; }\n"},
        )
        self.assertEqual(self.publish("demo").returncode, 0)
        # Remove tracked file from working tree without staging, mirroring apply-packages.sh.
        (self.checkout / "packages/demo/demo.install").unlink()

        result = self.publish("demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(self.remote_files(remote)), {"PKGBUILD", ".SRCINFO"})
        subject = self.git(remote, "log", "-1", "--format=%s", "master").stdout.strip()
        self.assertRegex(
            subject,
            r"^Update packaging \(https://github\.com/liblaf/aur/commit/[0-9a-f]+\)$",
        )

    def test_refuses_to_overwrite_newer_aur_version_including_epoch(self):
        cases = [
            ("2.0.0", "1", None, "1.0.0", "1", None),
            ("1.0.0", "1", "1", "2.0.0", "1", None),
        ]
        for aur_ver, aur_rel, aur_epoch, local_ver, local_rel, local_epoch in cases:
            with self.subTest(aur=(aur_epoch, aur_ver, aur_rel)):
                name = f"pkg-{aur_epoch or 0}"
                remote = self.create_remote(name)
                seed = self.root / f"seed-{name}"
                self.git(self.root, "clone", "--quiet", str(remote), str(seed))
                self.write_package(
                    seed, name, aur_ver, aur_rel, epoch=aur_epoch, track=False
                )
                self.git(seed, "add", ".")
                self.commit(seed, "Co-maintainer upload")
                self.git(seed, "push", "--quiet", "origin", "HEAD:master")
                head_before = self.git(remote, "rev-parse", "master").stdout.strip()

                self.write_package(
                    self.checkout, name, local_ver, local_rel, epoch=local_epoch
                )
                result = self.publish(name)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("newer than", result.stderr)
                self.assertEqual(
                    self.git(remote, "rev-parse", "master").stdout.strip(), head_before
                )

    def test_rejects_invalid_names_empty_files_and_malformed_srcinfo(self):
        for bad_name in (".", "..", "../escape", "-bad", "UPPER"):
            with self.subTest(bad_name=bad_name):
                result = self.publish(bad_name)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("invalid package name", result.stderr)

        empty_pkg = self.checkout / "packages/empty"
        empty_pkg.mkdir(parents=True)
        (empty_pkg / "PKGBUILD").write_text("")
        (empty_pkg / ".SRCINFO").write_text("pkgbase = empty\n")
        empty_result = self.publish("empty")
        self.assertNotEqual(empty_result.returncode, 0)
        self.assertIn("expected PKGBUILD and .SRCINFO", empty_result.stderr)

        pkg = self.checkout / "packages/broken"
        pkg.mkdir(parents=True)
        (pkg / "PKGBUILD").write_text("pkgname=broken\n")
        (pkg / ".SRCINFO").write_text(
            "pkgbase = broken\n\tpkgver = 1.0\n\tpkgver = 2.0\n\tpkgrel = 1\n"
        )
        result = self.publish("broken")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid .SRCINFO version fields", result.stderr)
