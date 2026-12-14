#!/usr/bin/env bash
# Run as the unprivileged builder in a disposable Arch container.
set -euo pipefail

name=${1:?package name required}
if [[ ! $name =~ ^[a-z0-9@_+][a-z0-9@._+-]*$ || ! -f packages/$name/PKGBUILD ]]; then
  echo "$name: invalid package name" >&2
  exit 1
fi

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/out"

check_namcap() {
  namcap "$@" | tee "$work/namcap.log"
  if grep -Fq ' E: ' "$work/namcap.log"; then exit 1; fi
}

(
  cd "packages/$name"
  # Only install build outputs, never a .pkg.tar.zst downloaded as a source.
  export BUILDDIR="$work" SRCDEST="${SRCDEST:-$work}" PKGDEST="$work/out"
  makepkg --printsrcinfo | diff -u .SRCINFO -
  check_namcap PKGBUILD
  shellcheck PKGBUILD
  makepkg --syncdeps --noconfirm --cleanbuild --clean
)

packages=("$work"/out/*.pkg.tar.zst)
sudo pacman -U --noconfirm "${packages[@]}"
if [[ $name == faceform-wrap ]]; then
  # Wrap embeds Python. namcap 3.6 only honors the last rule in --exclude.
  rules=$(namcap --list |
    sed -nE 's/^([[:alnum:]_]+)[[:space:]]*:.*/\1/p' |
    grep -vxE 'pydepends|shebangdepends' |
    paste -sd,)
  check_namcap --rules "$rules" "${packages[@]}"
else
  check_namcap "${packages[@]}"
fi
sudo bash scripts/smoke.sh "$name"
