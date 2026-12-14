"""Exercise recipe artifacts with offline staging, ZIP extraction and application."""

import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def parse_github_output(text: str) -> dict[str, str]:
    outputs: dict[str, str] = {}
    for line in text.splitlines():
        key, value = line.split("=", 1)
        outputs[key] = value
    return outputs


class PackageArtifactTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        for name in ("faceform-wrap", "mihomo-smart-bin"):
            self.write_recipe(self.checkout, name, "old")
        self.git("init", "--quiet")
        self.git("add", "packages")
        self.git(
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
            "--message=Initial recipes",
        )
        self.runner_temp = self.root / "release-temp"
        self.download = self.runner_temp / "packages"
        self.output = self.root / "github-output"

    def git(self, *arguments):
        return subprocess.run(
            ["git", *arguments],
            cwd=self.checkout,
            check=True,
            capture_output=True,
            text=True,
        )

    def write_recipe(
        self, checkout, name, version, *, extra=None, include_launcher=True
    ):
        recipe = checkout / "packages" / name
        recipe.mkdir(parents=True, exist_ok=True)
        contents = {
            "PKGBUILD": f"pkgname={name}\npkgver={version}\n",
            ".SRCINFO": f"pkgbase = {name}\n\tpkgver = {version}\n",
        }
        if include_launcher:
            contents["launcher.sh"] = f"#!/bin/sh\necho {name}-{version}\n"
        if extra:
            contents.update(extra)
        for filename, content in contents.items():
            path = recipe / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        return contents

    def stage_and_download(
        self, name, *, version="tested", extra=None, include_launcher=True
    ):
        build = self.root / f"build-{name}"
        contents = self.write_recipe(
            build,
            name,
            version,
            extra=extra,
            include_launcher=include_launcher,
        )
        build_temp = self.root / f"temp-{name}"
        subprocess.run(
            ["bash", str(SCRIPTS / "stage-package.sh"), name],
            cwd=build,
            env={**os.environ, "RUNNER_TEMP": str(build_temp)},
            check=True,
            capture_output=True,
            text=True,
        )
        staging = build_temp / "artifacts"
        archive_path = self.root / f"package-{name}.zip"
        # upload-artifact stores paths relative to its selected upload directory.
        with ZipFile(archive_path, "w") as archive:
            for path in staging.rglob("*"):
                if path.is_file():
                    archive.write(path, path.relative_to(staging))
        with ZipFile(archive_path) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {f"package-{name}/{filename}" for filename in contents},
            )
            # merge-multiple extracts every archive into this same directory.
            archive.extractall(self.download)
        return contents

    def apply(self):
        return subprocess.run(
            ["bash", str(SCRIPTS / "apply-packages.sh")],
            cwd=self.checkout,
            env={
                **os.environ,
                "RUNNER_TEMP": str(self.runner_temp),
                "GITHUB_OUTPUT": str(self.output),
            },
            capture_output=True,
            text=True,
        )

    def assert_applied(self, recipes, *, changed: bool = True):
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        names = sorted(recipes)
        for name in names:
            package_dir = self.checkout / "packages" / name
            self.assertFalse(package_dir.is_symlink())
            actual_paths = {
                path.relative_to(package_dir).as_posix()
                for path in package_dir.rglob("*")
                if path.is_file()
            }
            self.assertEqual(actual_paths, set(recipes[name]))
            for filename, content in recipes[name].items():
                self.assertEqual((package_dir / filename).read_text(), content)
        outputs = parse_github_output(self.output.read_text())
        self.assertEqual(
            outputs,
            {"names": " ".join(names), "changed": "true" if changed else "false"},
        )

    def test_single_faceform_archive_preserves_wrapper_and_srcinfo(self):
        self.assert_applied({"faceform-wrap": self.stage_and_download("faceform-wrap")})
        self.assertIn(
            "pkgver=old",
            (self.checkout / "packages/mihomo-smart-bin/PKGBUILD").read_text(),
        )

    def test_two_archives_merge_and_apply_their_own_recipes(self):
        # Download order does not determine the package names output order.
        recipes = {
            name: self.stage_and_download(name)
            for name in ("mihomo-smart-bin", "faceform-wrap")
        }
        self.assert_applied(recipes)

    def test_unchanged_recipe_reports_changed_false(self):
        recipe = self.stage_and_download("mihomo-smart-bin", version="old")
        self.assert_applied({"mihomo-smart-bin": recipe}, changed=False)

    def test_deleted_files_are_removed_from_checkout(self):
        recipe = self.stage_and_download("mihomo-smart-bin", include_launcher=False)
        self.assert_applied({"mihomo-smart-bin": recipe}, changed=True)
        self.assertFalse(
            (self.checkout / "packages/mihomo-smart-bin/launcher.sh").exists()
        )

    def test_subdirectories_and_spaces_in_filenames_are_preserved(self):
        recipe = self.stage_and_download(
            "faceform-wrap",
            extra={"nested/space file.txt": "payload\n"},
        )
        self.assert_applied({"faceform-wrap": recipe})

    def test_stage_cleans_stale_artifact_files_and_rejects_invalid_names(self):
        build = self.root / "build-stale"
        self.write_recipe(build, "mihomo-smart-bin", "tested")
        build_temp = self.root / "temp-stale"
        stale = build_temp / "artifacts/package-mihomo-smart-bin/stale.txt"
        stale.parent.mkdir(parents=True)
        stale.write_text("leftover\n")
        subprocess.run(
            ["bash", str(SCRIPTS / "stage-package.sh"), "mihomo-smart-bin"],
            cwd=build,
            env={**os.environ, "RUNNER_TEMP": str(build_temp)},
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertFalse(stale.exists())
        for bad_name in (".", "..", "../escape", "-bad", "UPPER"):
            with self.subTest(bad_name=bad_name):
                result = subprocess.run(
                    ["bash", str(SCRIPTS / "stage-package.sh"), bad_name],
                    cwd=build,
                    env={**os.environ, "RUNNER_TEMP": str(build_temp)},
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(result.stderr, re.escape("invalid package name"))

    def test_empty_artifact_set_fails_instead_of_succeeding_without_packages(self):
        self.download.mkdir(parents=True)
        result = self.apply()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No tested package artifacts found", result.stderr)
        self.assertFalse(self.output.exists())

    def test_incomplete_empty_directory_or_symlink_artifact_fails_before_applying(self):
        for mode in ("missing", "empty", "directory", "symlink"):
            with self.subTest(mode=mode):
                self.setUp()
                self.stage_and_download("faceform-wrap")
                if mode == "symlink":
                    target = self.root / "symlink-target"
                    target.mkdir()
                    (target / "PKGBUILD").write_text("pkgname=mihomo-smart-bin\n")
                    (target / ".SRCINFO").write_text("pkgbase = mihomo-smart-bin\n")
                    (self.download / "package-mihomo-smart-bin").symlink_to(target)
                else:
                    self.stage_and_download("mihomo-smart-bin")
                    srcinfo = self.download / "package-mihomo-smart-bin/.SRCINFO"
                    if mode == "missing":
                        srcinfo.unlink()
                    elif mode == "empty":
                        srcinfo.write_text("")
                    elif mode == "directory":
                        srcinfo.unlink()
                        srcinfo.mkdir()
                        (srcinfo / "dummy").write_text("not a file\n")
                result = self.apply()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("expected PKGBUILD and .SRCINFO", result.stderr)
                self.assertIn(
                    "pkgver=old",
                    (self.checkout / "packages/faceform-wrap/PKGBUILD").read_text(),
                )
                self.assertFalse(self.output.exists())

    def test_unknown_and_traversal_package_names_fail_without_mutating_checkout(self):
        for bad_name in ("unknown-package", ".", "..", "-bad"):
            with self.subTest(bad_name=bad_name):
                self.setUp()
                artifact = self.download / f"package-{bad_name}"
                artifact.mkdir(parents=True)
                (artifact / "PKGBUILD").write_text("pkgname=bad\n")
                (artifact / ".SRCINFO").write_text("pkgbase = bad\n")
                result = self.apply()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    f"{bad_name}: no package directory in the checkout", result.stderr
                )
                self.assertTrue(
                    (self.checkout / "packages/mihomo-smart-bin/PKGBUILD").is_file()
                )
                self.assertFalse((self.checkout / "packages/unknown-package").exists())
                self.assertFalse(self.output.exists())
