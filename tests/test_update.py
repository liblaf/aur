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


def deb_download(architecture="x64", version="1.2.2"):
    file_arch = {"x64": "amd64", "arm64": "arm64"}[architecture]
    url = (
        f"https://gitcode.com/Pylogmon/Manggo/releases/download/{version}/"
        f"manggo_{version}_{file_arch}.deb"
    )
    return {
        "platform": "Linux",
        "architecture": architecture,
        "version": version,
        "systemRequirements": "Ubuntu/Debian",
        "target": {"kind": "externalUrl", "externalUrl": url, "href": url},
    }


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


class ManggoReleaseTests(TestCase):
    def discover(self, *items):
        data = {
            "data": {"sections": [{"type": "download", "download": {"items": items}}]}
        }
        with patch.object(update, "get_json", return_value=data):
            return update.manggo({"pkgver": "1.2.2"})

    def test_current_homepage_schema_discovers_debian_release(self):
        self.assertEqual(
            self.discover(deb_download(), deb_download("arm64")),
            {"pkgver": "1.2.2"},
        )

    def test_other_downloads_do_not_contribute_versions(self):
        rpm = deb_download(version="9.0.0")
        rpm["systemRequirements"] = "deb"
        rpm["target"] = {"href": "https://example.com/manggo.rpm?filename=manggo.deb"}
        windows = deb_download(version="9.1.0")
        windows["platform"] = "Windows"
        unsupported_arch = deb_download(version="9.2.0")
        unsupported_arch["architecture"] = "x86"
        self.assertEqual(
            self.discover(deb_download(), rpm, windows, unsupported_arch),
            {"pkgver": "1.2.2"},
        )

    def test_debian_url_query_and_fragment_do_not_hide_file_type(self):
        item = deb_download()
        item["target"]["href"] += "?download=1#binary"
        self.assertEqual(self.discover(item), {"pkgver": "1.2.2"})

    def test_external_url_is_used_when_href_is_absent_or_empty(self):
        for href in (None, ""):
            with self.subTest(href=href):
                item = deb_download()
                if href is None:
                    item["target"].pop("href")
                else:
                    item["target"]["href"] = href
                self.assertEqual(self.discover(item), {"pkgver": "1.2.2"})

    def test_null_target_and_null_urls_are_ignored(self):
        null_target = deb_download(version="9.0.0")
        null_target["target"] = None
        null_urls = deb_download(version="9.1.0")
        null_urls["target"] = {"href": None, "externalUrl": None}
        self.assertEqual(
            self.discover(deb_download(), null_target, null_urls),
            {"pkgver": "1.2.2"},
        )

    def test_href_takes_precedence_over_external_url(self):
        item = deb_download(version="9.0.0")
        item["target"]["href"] = "https://example.com/manggo.rpm"
        self.assertEqual(self.discover(deb_download(), item), {"pkgver": "1.2.2"})

    def test_missing_debian_download_fails(self):
        missing_target = deb_download()
        missing_target.pop("target")
        for items in ((), (missing_target,)):
            with self.subTest(items=items):
                with self.assertRaisesRegex(RuntimeError, r"found \[\]"):
                    self.discover(*items)

    def test_selected_download_without_version_fails(self):
        item = deb_download()
        item.pop("version")
        with self.assertRaises(KeyError):
            self.discover(item)

    def test_malformed_or_malicious_version_fails(self):
        for bad_version in ("1.2.2;id", "1.2.2\n$(id)", "", None, 123):
            with self.subTest(bad_version=bad_version):
                item = deb_download()
                item["version"] = bad_version
                with self.assertRaisesRegex(RuntimeError, r"unexpected Manggo version"):
                    self.discover(item)

    def test_conflicting_debian_versions_fail(self):
        with self.assertRaisesRegex(RuntimeError, r"found \['1\.2\.2', '1\.2\.3'\]"):
            self.discover(deb_download(), deb_download("arm64", "1.2.3"))

    def test_version_prefix_is_normalized_before_comparison(self):
        item = deb_download("arm64")
        item["version"] = "v1.2.2"
        self.assertEqual(self.discover(deb_download(), item), {"pkgver": "1.2.2"})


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
            pkg = root / "packages/manggo"
            pkg.mkdir(parents=True)
            original_pkgbuild = "pkgname=manggo\npkgver=1.0.0\npkgrel=2\n"
            original_srcinfo = "pkgbase = manggo\n\tpkgver = 1.0.0\n\tpkgrel = 2\n"
            (pkg / "PKGBUILD").write_text(original_pkgbuild)
            (pkg / ".SRCINFO").write_text(original_srcinfo)

            def fail_after_mutating_both(args, **_kwargs):
                if args == ["updpkgsums"]:
                    # Simulate updpkgsums rewriting checksums in PKGBUILD.
                    (pkg / "PKGBUILD").write_text(
                        "pkgname=manggo\npkgver=1.1.0\npkgrel=1\nsha256sums=('deadbeef')\n"
                    )
                    return subprocess.CompletedProcess(args, 0, stdout="")
                # Simulate a partial/corrupted .SRCINFO before makepkg fails.
                (pkg / ".SRCINFO").write_text("partial-srcinfo")
                raise subprocess.CalledProcessError(1, args)

            with (
                patch.object(update, "ROOT", root),
                patch.dict(update.CHECKS, {"manggo": lambda _cur: {"pkgver": "1.1.0"}}),
                patch.object(update, "run", return_value="1"),
                patch.object(
                    update.subprocess, "run", side_effect=fail_after_mutating_both
                ),
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    update.update("manggo")

            self.assertEqual((pkg / "PKGBUILD").read_text(), original_pkgbuild)
            self.assertEqual((pkg / ".SRCINFO").read_text(), original_srcinfo)

    def test_update_rejects_downgrade_before_modifying_pkgbuild(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "packages/manggo"
            pkg.mkdir(parents=True)
            original_pkgbuild = "pkgname=manggo\npkgver=2.0.0\npkgrel=1\n"
            (pkg / "PKGBUILD").write_text(original_pkgbuild)

            with (
                patch.object(update, "ROOT", root),
                patch.dict(update.CHECKS, {"manggo": lambda _cur: {"pkgver": "1.9.0"}}),
                patch.object(update, "run", return_value="-1"),
            ):
                with self.assertRaisesRegex(RuntimeError, r"is not newer than 2\.0\.0"):
                    update.update("manggo")

            self.assertEqual((pkg / "PKGBUILD").read_text(), original_pkgbuild)

    def test_update_writes_exact_srcinfo_and_resets_pkgrel_on_new_pkgver(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "packages/manggo"
            pkg.mkdir(parents=True)
            (pkg / "PKGBUILD").write_text("pkgname=manggo\npkgver=1.0.0\npkgrel=3\n")
            (pkg / ".SRCINFO").write_text("old\n")

            def fake_subprocess_run(args, **_kwargs):
                if args == ["updpkgsums"]:
                    return subprocess.CompletedProcess(args, 0, stdout="")
                if args == ["makepkg", "--printsrcinfo"]:
                    return subprocess.CompletedProcess(
                        args, 0, stdout="pkgbase = manggo\n\tpkgver = 1.1.0\n\n"
                    )
                raise AssertionError(f"unexpected command: {args}")

            with (
                patch.object(update, "ROOT", root),
                patch.dict(update.CHECKS, {"manggo": lambda _cur: {"pkgver": "1.1.0"}}),
                patch.object(update, "run", return_value="1"),
                patch.object(update.subprocess, "run", side_effect=fake_subprocess_run),
            ):
                self.assertTrue(update.update("manggo"))

            self.assertEqual(
                (pkg / "PKGBUILD").read_text(),
                "pkgname=manggo\npkgver=1.1.0\npkgrel=1\n",
            )
            self.assertEqual(
                (pkg / ".SRCINFO").read_text(),
                "pkgbase = manggo\n\tpkgver = 1.1.0\n\n",
            )
