#!/usr/bin/env python3
"""Check upstream releases and update PKGBUILD and .SRCINFO in place.

Run on Arch Linux (needs makepkg, updpkgsums, vercmp, bsdtar, and git).
Prints "changed" or "unchanged" for each package.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = "liblaf-aur-updater/1 (+https://github.com/liblaf/aur)"
KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
VALUE_RE = re.compile(r"[0-9A-Za-z._+]+")
PKGVER_RE = re.compile(r"[0-9][0-9A-Za-z._+]*")
PKGREL_RE = re.compile(r"[1-9][0-9]*")
SCALAR_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)=('[^'\n]*'|\"[^\"\n]*\"|[^'\"(\s#\n]+)(?:\s+#.*)?$",
    re.MULTILINE,
)


def request(url: str, method: str = "GET") -> urllib.request.Request:
    req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
    if url.startswith("https://api.github.com/") and (
        token := os.environ.get("GH_TOKEN")
    ):
        req.add_unredirected_header("Authorization", "Bearer " + token)
    return req


def get_json(url: str):
    with urllib.request.urlopen(request(url), timeout=60) as response:
        return json.load(response)


def run(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        args, cwd=cwd, check=True, text=True, stdout=subprocess.PIPE
    ).stdout.strip()


def parse_assignments(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for key, raw in SCALAR_RE.findall(text):
        if key in values:
            raise RuntimeError(f"duplicate PKGBUILD assignment: {key}")
        values[key] = (
            raw[1:-1]
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\""
            else raw
        )
    return values


def validate_change(key: str, value: str) -> None:
    if not KEY_RE.fullmatch(key):
        raise RuntimeError(f"invalid PKGBUILD key: {key!r}")
    if key == "pkgver":
        if not PKGVER_RE.fullmatch(value):
            raise RuntimeError(f"invalid pkgver: {value!r}")
    elif key == "pkgrel":
        if not PKGREL_RE.fullmatch(value):
            raise RuntimeError(f"invalid pkgrel: {value!r}")
    elif not VALUE_RE.fullmatch(value):
        raise RuntimeError(f"invalid PKGBUILD value for {key}: {value!r}")


def manggo(current: dict[str, str]) -> dict[str, str]:
    data = get_json("https://manggo.pylogmon.cn/api/v1/public/homepage?locale=en")
    section = next(
        (s for s in data["data"]["sections"] if s.get("type") == "download"),
        None,
    )
    if section is None:
        raise RuntimeError("Manggo homepage has no download section")
    items = section["download"]["items"]
    versions = set()
    for item in items:
        if item.get("platform") != "Linux" or item.get("architecture") not in (
            "x64",
            "arm64",
        ):
            continue
        target = item.get("target") or {}
        url = target.get("href") or target.get("externalUrl") or ""
        if urllib.parse.urlsplit(url).path.endswith(".deb"):
            raw_version = item["version"]
            if not isinstance(raw_version, str):
                raise RuntimeError(f"unexpected Manggo version: {raw_version!r}")
            match = re.fullmatch(r"v?([0-9]+(?:\.[0-9]+)*)", raw_version)
            if not match:
                raise RuntimeError(f"unexpected Manggo version: {raw_version!r}")
            versions.add(match[1])
    if len(versions) != 1:
        raise RuntimeError(
            f"expected one Manggo Linux version, found {sorted(versions)}"
        )
    return {"pkgver": versions.pop()}


def mihomo_smart_bin(current: dict[str, str]) -> dict[str, str]:
    api = "https://api.github.com/repos/vernesong/mihomo/releases/tags/"
    names = [a["name"] for a in get_json(api + "Prerelease-Alpha")["assets"]]
    commits = [
        m[1]
        for name in names
        if (
            m := re.fullmatch(
                r"mihomo-linux-amd64-v3-alpha-smart-([0-9a-f]{7,40})\.pkg\.tar\.zst",
                name,
            )
        )
    ]
    if len(commits) != 1:
        raise RuntimeError("expected one amd64-v3 Smart package in Prerelease-Alpha")
    commit = commits[0]
    if commit == current["_commit"]:
        model = next(
            (
                a
                for a in get_json(api + "LightGBM-Model")["assets"]
                if a["name"] == "Model-large.bin"
            ),
            None,
        )
        if model is None:
            raise RuntimeError("LightGBM-Model release has no Model-large.bin asset")
        digest = model.get("digest") or ""
        digest_match = re.fullmatch(r"sha256:([0-9a-f]{64})", digest)
        if not digest_match:
            raise RuntimeError(f"unexpected Model-large.bin digest: {digest!r}")
        source_match = re.search(
            r"^source=\(([^)]*)\)", current["__text__"], re.MULTILINE
        )
        if not source_match:
            raise RuntimeError("mihomo-smart-bin PKGBUILD has no source array")
        sources = re.sub(r"#.*$", "", source_match[1], flags=re.MULTILINE).split()
        sums_match = re.search(
            r"^sha256sums=\(([^)]*)\)", current["__text__"], re.MULTILINE
        )
        if not sums_match:
            raise RuntimeError("mihomo-smart-bin PKGBUILD has no sha256sums array")
        sums = re.sub(r"#.*$", "", sums_match[1], flags=re.MULTILINE).split()
        if len(sources) != len(sums):
            raise RuntimeError("mihomo-smart-bin source and sha256sums lengths differ")
        model_indexes = [
            index
            for index, entry in enumerate(sources)
            if "Model-large" in entry.strip("'\"")
        ]
        if len(model_indexes) != 1:
            raise RuntimeError(
                "expected one Model-large entry in mihomo-smart-bin source array"
            )
        model_sum = sums[model_indexes[0]].strip("'\"")
        if not re.fullmatch(r"[0-9a-f]{64}", model_sum):
            raise RuntimeError(
                f"unexpected Model-large sha256sum in PKGBUILD: {model_sum!r}"
            )
        # A new model without a new binary is a package release of the same version.
        if digest_match[1] != model_sum:
            return {"pkgrel": str(int(current["pkgrel"]) + 1)}
        return {}
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / "mihomo.pkg.tar.zst"
        url = (
            "https://github.com/vernesong/mihomo/releases/download/Prerelease-Alpha/"
            f"mihomo-linux-amd64-v3-alpha-smart-{commit}.pkg.tar.zst"
        )
        with urllib.request.urlopen(request(url), timeout=300) as response:
            archive.write_bytes(response.read())
        info = run("bsdtar", "-xOf", str(archive), ".PKGINFO")
        base_match = re.search(
            r"^pkgver = ([0-9]+\.[0-9]+\.[0-9]+)\.alpha", info, re.MULTILINE
        )
        if not base_match:
            raise RuntimeError("upstream .PKGINFO has no alpha pkgver")
        base = base_match[1]
        # The upstream commit count keeps snapshots of one base version ordered.
        repo = Path(directory) / "mihomo.git"
        run("git", "init", "--quiet", "--bare", str(repo))
        run(
            "git",
            "-C",
            str(repo),
            "fetch",
            "--quiet",
            "--filter=blob:none",
            "--no-tags",
            "https://github.com/vernesong/mihomo.git",
            "refs/tags/Prerelease-Alpha:refs/tags/upstream",
        )
        head = run("git", "-C", str(repo), "rev-parse", "refs/tags/upstream^{commit}")
        if not head.startswith(commit):
            raise RuntimeError("Prerelease-Alpha tag does not match its release asset")
        count = run("git", "-C", str(repo), "rev-list", "--count", head)
    return {"pkgver": f"{base}.alpha.smart.r{count}.g{commit}", "_commit": commit}


def faceform_wrap(current: dict[str, str]) -> dict[str, str]:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(
            request("https://customer.faceform.com/customer/dl/Wrap/Linux", "HEAD"),
            timeout=60,
        ):
            raise RuntimeError("Faceform download link did not redirect")
    except urllib.error.HTTPError as error:
        try:
            if error.code not in (301, 302, 303, 307, 308):
                raise
            location = error.headers.get("Location", "")
        finally:
            error.close()
    match = re.fullmatch(
        r"https://downloads\.faceform\.com/file/faceform/Wrap/"
        r"([0-9]+(?:\.[0-9]+)*)/([0-9a-f]+)/"
        r"Faceform_Wrap_\1_Linux\.tar\.xz",
        location,
    )
    if not match:
        raise RuntimeError(f"unexpected Faceform download location: {location!r}")
    changes = {"pkgver": match[1], "_download_id": match[2]}
    if match[1] == current["pkgver"] and match[2] != current["_download_id"]:
        changes["pkgrel"] = str(int(current["pkgrel"]) + 1)
    return changes


CHECKS = {
    "faceform-wrap": faceform_wrap,
    "manggo": manggo,
    "mihomo-smart-bin": mihomo_smart_bin,
}


def update(name: str) -> bool:
    root = ROOT / "packages" / name
    recipe = root / "PKGBUILD"
    srcinfo = root / ".SRCINFO"
    original = recipe.read_text()
    original_srcinfo = srcinfo.read_text() if srcinfo.exists() else None
    current = parse_assignments(original)
    changes = CHECKS[name](current | {"__text__": original})
    changes = {
        key: value for key, value in changes.items() if current.get(key) != value
    }
    if not changes:
        return False
    for key, value in changes.items():
        validate_change(key, value)
    if "pkgver" in changes:
        if int(run("vercmp", changes["pkgver"], current["pkgver"])) <= 0:
            raise RuntimeError(
                f"{name}: upstream {changes['pkgver']} is not newer than {current['pkgver']}"
            )
        changes.setdefault("pkgrel", "1")
    text = original
    for key, value in changes.items():
        text, count = re.subn(
            rf"^{re.escape(key)}=.*$",
            lambda _, k=key, v=value: f"{k}={v}",
            text,
            count=1,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise RuntimeError(f"{name}: PKGBUILD has no {key} assignment")
    recipe.write_text(text)
    try:
        with tempfile.TemporaryDirectory() as sources:
            subprocess.run(
                ["updpkgsums"],
                cwd=root,
                check=True,
                env=os.environ | {"SRCDEST": sources},
            )
        srcinfo_text = subprocess.run(
            ["makepkg", "--printsrcinfo"],
            cwd=root,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        ).stdout
        srcinfo.write_text(srcinfo_text)
    except BaseException:
        recipe.write_text(original)
        if original_srcinfo is None:
            srcinfo.unlink(missing_ok=True)
        else:
            srcinfo.write_text(original_srcinfo)
        raise
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "packages",
        nargs="*",
        metavar="package",
        help=f"default: all of {', '.join(CHECKS)}",
    )
    names = parser.parse_args().packages or list(CHECKS)
    if unknown := set(names) - set(CHECKS):
        parser.error(f"unknown package: {', '.join(sorted(unknown))}")
    failed = False
    for name in names:
        try:
            print(f"{name}: {'changed' if update(name) else 'unchanged'}")
        except Exception as error:
            print(
                f"{name}: update failed: {type(error).__name__}: {error}",
                file=sys.stderr,
            )
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
