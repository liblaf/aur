"""Regression tests for upstream release discovery and updater invariants."""

import io
import os
import subprocess
import urllib.error
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from scripts import update


def make_http_error(code: int, headers: dict[str, str] | None = None):
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError(
        "https://customer.faceform.com/customer/dl/Wrap/Linux",
        code,
        "status",
        msg,
        io.BytesIO(b""),
    )


class FaceformWrapReleaseTests(TestCase):
    def run_check(self, current, side_effect):
        opener = MagicMock()
        opener.open.side_effect = side_effect
        with patch.object(update.urllib.request, "build_opener", return_value=opener):
            return update.faceform_wrap(current)

    def test_redirect_returns_version_and_download_id(self):
        location = (
            "https://downloads.faceform.com/file/faceform/Wrap/"
            "2026.12.1/deadbeef0123456789abcdef/Faceform_Wrap_2026.12.1_Linux.tar.xz"
        )
        result = self.run_check(
            {"pkgver": "2026.11.6", "pkgrel": "1", "_download_id": "aaaa"},
            make_http_error(302, {"Location": location}),
        )
        self.assertEqual(
            result,
            {"pkgver": "2026.12.1", "_download_id": "deadbeef0123456789abcdef"},
        )

    def test_same_pkgver_with_new_download_id_bumps_pkgrel(self):
        location = (
            "https://downloads.faceform.com/file/faceform/Wrap/"
            "2026.11.6/bbbbbbbb/Faceform_Wrap_2026.11.6_Linux.tar.xz"
        )
        result = self.run_check(
            {"pkgver": "2026.11.6", "pkgrel": "2", "_download_id": "aaaaaaaa"},
            make_http_error(302, {"Location": location}),
        )
        self.assertEqual(
            result,
            {"pkgver": "2026.11.6", "_download_id": "bbbbbbbb", "pkgrel": "3"},
        )

    def test_non_redirect_200_fails(self):
        response = MagicMock()
        response.__enter__.return_value = response
        with self.assertRaisesRegex(RuntimeError, r"did not redirect"):
            self.run_check(
                {"pkgver": "2026.11.6", "pkgrel": "1", "_download_id": "aaaa"},
                lambda *_args, **_kwargs: response,
            )

    def test_http_404_reraises(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.run_check(
                {"pkgver": "2026.11.6", "pkgrel": "1", "_download_id": "aaaa"},
                make_http_error(404),
            )
        self.assertEqual(ctx.exception.code, 404)

    def test_unexpected_location_fails(self):
        with self.assertRaisesRegex(
            RuntimeError, r"unexpected Faceform download location"
        ):
            self.run_check(
                {"pkgver": "2026.11.6", "pkgrel": "1", "_download_id": "aaaa"},
                make_http_error(302, {"Location": "https://example.com/other.tar.xz"}),
            )


class MihomoSmartBinReleaseTests(TestCase):
    SAMPLE_PKGBUILD = (
        "pkgname=mihomo-smart-bin\n"
        "pkgver=1.19.35.alpha.smart.r4870.g1348c4d\n"
        "pkgrel=2\n"
        "_commit=1348c4d\n"
        "source=(\n"
        '  "mihomo-${_commit}.pkg.tar.zst::https://example.com/mihomo.pkg.tar.zst"\n'
        '  "Model-large-${pkgver}-${pkgrel}.bin::https://example.com/Model-large.bin"\n'
        ")\n"
        "sha256sums=('" + "a" * 64 + "'\n"
        "            # model checksum\n"
        "            '" + "b" * 64 + "')\n"
    )

    def current(self, text: str | None = None):
        return {
            "pkgver": "1.19.35.alpha.smart.r4870.g1348c4d",
            "pkgrel": "2",
            "_commit": "1348c4d",
            "__text__": self.SAMPLE_PKGBUILD if text is None else text,
        }

    def test_same_commit_and_same_model_digest_returns_empty(self):
        responses = [
            {
                "assets": [
                    {"name": "mihomo-linux-amd64-v3-alpha-smart-1348c4d.pkg.tar.zst"}
                ]
            },
            {"assets": [{"name": "Model-large.bin", "digest": "sha256:" + "b" * 64}]},
        ]
        with patch.object(update, "get_json", side_effect=responses):
            self.assertEqual(update.mihomo_smart_bin(self.current()), {})

    def test_same_commit_and_new_model_digest_bumps_pkgrel(self):
        responses = [
            {
                "assets": [
                    {"name": "mihomo-linux-amd64-v3-alpha-smart-1348c4d.pkg.tar.zst"}
                ]
            },
            {"assets": [{"name": "Model-large.bin", "digest": "sha256:" + "c" * 64}]},
        ]
        with patch.object(update, "get_json", side_effect=responses):
            self.assertEqual(update.mihomo_smart_bin(self.current()), {"pkgrel": "3"})

    def test_model_index_tracks_source_entry_position(self):
        reordered = (
            "pkgname=mihomo-smart-bin\n"
            "pkgver=1.19.35.alpha.smart.r4870.g1348c4d\n"
            "pkgrel=2\n"
            "_commit=1348c4d\n"
            "source=(\n"
            '  "Model-large-${pkgver}-${pkgrel}.bin::https://example.com/Model-large.bin"\n'
            '  "mihomo-${_commit}.pkg.tar.zst::https://example.com/mihomo.pkg.tar.zst"\n'
            ")\n"
            "sha256sums=('" + "b" * 64 + "' '" + "a" * 64 + "')\n"
        )
        responses = [
            {
                "assets": [
                    {"name": "mihomo-linux-amd64-v3-alpha-smart-1348c4d.pkg.tar.zst"}
                ]
            },
            {"assets": [{"name": "Model-large.bin", "digest": "sha256:" + "b" * 64}]},
        ]
        with patch.object(update, "get_json", side_effect=responses):
            self.assertEqual(update.mihomo_smart_bin(self.current(reordered)), {})

    def test_invalid_source_or_checksum_array_fails_fast(self):
        cases = [
            (
                "length mismatch",
                "source=('Model-large.bin')\nsha256sums=('"
                + "a" * 64
                + "' '"
                + "b" * 64
                + "')\n",
                r"lengths differ",
            ),
            (
                "missing model source",
                "source=('a.bin' 'b.bin')\nsha256sums=('"
                + "a" * 64
                + "' '"
                + "b" * 64
                + "')\n",
                r"expected one Model-large entry",
            ),
            (
                "SKIP checksum",
                "source=('a.bin' 'Model-large.bin')\nsha256sums=('"
                + "a" * 64
                + "' 'SKIP')\n",
                r"unexpected Model-large sha256sum",
            ),
        ]
        for label, text, pattern in cases:
            with self.subTest(label=label):
                responses = [
                    {
                        "assets": [
                            {
                                "name": "mihomo-linux-amd64-v3-alpha-smart-1348c4d.pkg.tar.zst"
                            }
                        ]
                    },
                    {
                        "assets": [
                            {"name": "Model-large.bin", "digest": "sha256:" + "b" * 64}
                        ]
                    },
                ]
                with patch.object(update, "get_json", side_effect=responses):
                    with self.assertRaisesRegex(RuntimeError, pattern):
                        update.mihomo_smart_bin(self.current(text))

    def test_invalid_model_digest_fails(self):
        for digest in (None, "", "sha512:" + "c" * 128, "sha256:nothex"):
            with self.subTest(digest=digest):
                responses = [
                    {
                        "assets": [
                            {
                                "name": "mihomo-linux-amd64-v3-alpha-smart-1348c4d.pkg.tar.zst"
                            }
                        ]
                    },
                    {"assets": [{"name": "Model-large.bin", "digest": digest}]},
                ]
                with patch.object(update, "get_json", side_effect=responses):
                    with self.assertRaisesRegex(
                        RuntimeError, r"unexpected Model-large\.bin digest"
                    ):
                        update.mihomo_smart_bin(self.current())

    def test_new_commit_builds_ordered_pkgver(self):
        responses = [
            {
                "assets": [
                    {"name": "mihomo-linux-amd64-v3-alpha-smart-abcdef1.pkg.tar.zst"}
                ]
            }
        ]
        download = MagicMock()
        download.__enter__.return_value.read.return_value = b"fake-archive"

        def fake_run(*args, **_kwargs):
            if args[0] == "bsdtar":
                return "pkgname = mihomo\npkgver = 1.19.36.alpha.smart.abcdef1\n"
            if "rev-parse" in args:
                return "abcdef1234567890abcdef1234567890abcdef12"
            if "rev-list" in args:
                return "4871"
            return ""

        with (
            patch.object(update, "get_json", side_effect=responses),
            patch.object(update.urllib.request, "urlopen", return_value=download),
            patch.object(update, "run", side_effect=fake_run),
        ):
            self.assertEqual(
                update.mihomo_smart_bin(self.current()),
                {
                    "pkgver": "1.19.36.alpha.smart.r4871.gabcdef1",
                    "_commit": "abcdef1",
                },
            )


class UpdateWorkflowTests(TestCase):
    def test_request_uses_unredirected_authorization_for_github_api_only(self):
        with patch.dict(os.environ, {"GH_TOKEN": "secret-token"}, clear=False):
            api_req = update.request("https://api.github.com/repos/vernesong/mihomo")
            self.assertNotIn("Authorization", api_req.headers)
            self.assertEqual(
                api_req.unredirected_hdrs.get("Authorization"),
                "Bearer secret-token",
            )
            other_req = update.request("https://example.com/file.tar.xz")
            self.assertNotIn("Authorization", other_req.headers)
            self.assertNotIn("Authorization", other_req.unredirected_hdrs)

    def test_parse_assignments_handles_quotes_comments_and_duplicates(self):
        parsed = update.parse_assignments(
            "pkgname=demo\n"
            "pkgver='1.2.3' # inline comment\n"
            'pkgrel="4"\n'
            "_commit=abcdef1  # hash\n"
            "depends=('glibc')\n"
        )
        self.assertEqual(
            parsed,
            {
                "pkgname": "demo",
                "pkgver": "1.2.3",
                "pkgrel": "4",
                "_commit": "abcdef1",
            },
        )
        with self.assertRaisesRegex(RuntimeError, r"duplicate PKGBUILD assignment"):
            update.parse_assignments("pkgver=1.0\npkgver=2.0\n")

    def test_validate_change_rejects_shell_injection(self):
        for key, value in (
            ("pkgver", "1.0;id"),
            ("pkgver", "$(whoami)"),
            ("pkgver", ".1.0"),
            ("pkgrel", "0"),
            ("pkgrel", "1;rm"),
            ("_commit", "abc def"),
            ("1bad", "1.0"),
        ):
            with self.subTest(key=key, value=value):
                with self.assertRaises(RuntimeError):
                    update.validate_change(key, value)

    def test_update_rolls_back_pkgbuild_and_srcinfo_on_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "packages/demo"
            pkg.mkdir(parents=True)
            original_pkgbuild = "pkgname=demo\npkgver=1.0.0\npkgrel=2\n"
            original_srcinfo = "pkgbase = demo\n\tpkgver = 1.0.0\n\tpkgrel = 2\n"
            (pkg / "PKGBUILD").write_text(original_pkgbuild)
            (pkg / ".SRCINFO").write_text(original_srcinfo)

            def fail_after_mutating_both(args, **_kwargs):
                if args == ["updpkgsums"]:
                    # Simulate updpkgsums rewriting checksums in PKGBUILD.
                    (pkg / "PKGBUILD").write_text(
                        "pkgname=demo\npkgver=1.1.0\npkgrel=1\nsha256sums=('deadbeef')\n"
                    )
                    return subprocess.CompletedProcess(args, 0, stdout="")
                # Simulate a partial/corrupted .SRCINFO before makepkg fails.
                (pkg / ".SRCINFO").write_text("partial-srcinfo")
                raise subprocess.CalledProcessError(1, args)

            with (
                patch.object(update, "ROOT", root),
                patch.dict(update.CHECKS, {"demo": lambda _cur: {"pkgver": "1.1.0"}}),
                patch.object(update, "run", return_value="1"),
                patch.object(
                    update.subprocess, "run", side_effect=fail_after_mutating_both
                ),
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    update.update("demo")

            self.assertEqual((pkg / "PKGBUILD").read_text(), original_pkgbuild)
            self.assertEqual((pkg / ".SRCINFO").read_text(), original_srcinfo)

    def test_update_rejects_downgrade_before_modifying_pkgbuild(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "packages/demo"
            pkg.mkdir(parents=True)
            original_pkgbuild = "pkgname=demo\npkgver=2.0.0\npkgrel=1\n"
            (pkg / "PKGBUILD").write_text(original_pkgbuild)

            with (
                patch.object(update, "ROOT", root),
                patch.dict(update.CHECKS, {"demo": lambda _cur: {"pkgver": "1.9.0"}}),
                patch.object(update, "run", return_value="-1"),
            ):
                with self.assertRaisesRegex(RuntimeError, r"is not newer than 2\.0\.0"):
                    update.update("demo")

            self.assertEqual((pkg / "PKGBUILD").read_text(), original_pkgbuild)

    def test_update_writes_exact_srcinfo_and_resets_pkgrel_on_new_pkgver(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "packages/demo"
            pkg.mkdir(parents=True)
            (pkg / "PKGBUILD").write_text("pkgname=demo\npkgver=1.0.0\npkgrel=3\n")
            (pkg / ".SRCINFO").write_text("old\n")

            def fake_subprocess_run(args, **_kwargs):
                if args == ["updpkgsums"]:
                    return subprocess.CompletedProcess(args, 0, stdout="")
                if args == ["makepkg", "--printsrcinfo"]:
                    return subprocess.CompletedProcess(
                        args, 0, stdout="pkgbase = demo\n\tpkgver = 1.1.0\n\n"
                    )
                raise AssertionError(f"unexpected command: {args}")

            with (
                patch.object(update, "ROOT", root),
                patch.dict(update.CHECKS, {"demo": lambda _cur: {"pkgver": "1.1.0"}}),
                patch.object(update, "run", return_value="1"),
                patch.object(update.subprocess, "run", side_effect=fake_subprocess_run),
            ):
                self.assertTrue(update.update("demo"))

            self.assertEqual(
                (pkg / "PKGBUILD").read_text(),
                "pkgname=demo\npkgver=1.1.0\npkgrel=1\n",
            )
            self.assertEqual(
                (pkg / ".SRCINFO").read_text(),
                "pkgbase = demo\n\tpkgver = 1.1.0\n\n",
            )
