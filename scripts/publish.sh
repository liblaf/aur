#!/usr/bin/env bash
# Push packages/<name> to the AUR when its files differ from the AUR repository.
# Needs git, ssh, and vercmp; authentication comes from GIT_SSH_COMMAND.
set -euo pipefail

version() {
  local epoch pkgver pkgrel
  epoch=$(sed -n 's/^\tepoch = //p' "$1")
  pkgver=$(sed -n 's/^\tpkgver = //p' "$1")
  pkgrel=$(sed -n 's/^\tpkgrel = //p' "$1")
  if [[ -z $pkgver || -z $pkgrel || $pkgver == *$'\n'* || $pkgrel == *$'\n'* || $epoch == *$'\n'* ]]; then
    echo "$1: invalid .SRCINFO version fields" >&2
    return 1
  fi
  printf '%s\n' "${epoch:+${epoch}:}${pkgver}-${pkgrel}"
}

name=${1:?package name required}
if [[ ! $name =~ ^[a-z0-9@_+][a-z0-9@._+-]*$ ]]; then
  echo "${name}: invalid package name" >&2
  exit 1
fi
source_dir="packages/${name}"
if [[ ! -f "${source_dir}/PKGBUILD" || ! -s "${source_dir}/PKGBUILD" || ! -f "${source_dir}/.SRCINFO" || ! -s "${source_dir}/.SRCINFO" ]]; then
  echo "${source_dir}: expected PKGBUILD and .SRCINFO" >&2
  exit 1
fi
local_version=$(version "${source_dir}/.SRCINFO")

work=$(realpath -- "$(mktemp -d)")
trap 'rm -rf -- "${work}"' EXIT

git -c init.defaultBranch=master clone --quiet "ssh://aur@aur.archlinux.org/${name}.git" "${work}"
if [[ -f "${work}/.SRCINFO" ]]; then
  aur_version=$(version "${work}/.SRCINFO")
  # Never overwrite a newer release pushed by a co-maintainer.
  cmp=$(vercmp "${aur_version}" "${local_version}")
  if [[ ! $cmp =~ ^-?[0-9]+$ ]]; then
    echo "${name}: unexpected vercmp output: ${cmp}" >&2
    exit 1
  fi
  if ((cmp > 0)); then
    echo "${name}: AUR has ${aur_version}, newer than ${local_version}; import it first" >&2
    exit 1
  fi
fi

files=()
while IFS= read -r -d '' file; do
  if [[ -f "${source_dir}/${file}" || -L "${source_dir}/${file}" ]]; then
    files+=("${file}")
  fi
done < <(git -C "${source_dir}" ls-files -z --cached --others --exclude-standard -- .)
wait "$!"
if ((${#files[@]} == 0)); then
  echo "${name}: no files to publish in ${source_dir}" >&2
  exit 1
fi

git -C "${work}" rm -rq --ignore-unmatch .
(cd "${source_dir}" && cp -a --parents -t "${work}" -- "${files[@]}")
git -C "${work}" add -A
if git -C "${work}" diff --cached --quiet; then
  echo "${name}: AUR is up to date at ${local_version}"
  exit 0
fi

if [[ ${aur_version:-} == "${local_version}" ]]; then
  message="Update packaging (${GITHUB_SERVER_URL:-https://github.com}/liblaf/aur/commit/$(git rev-parse --short HEAD))"
else
  message="Update to ${local_version}"
fi
git -C "${work}" -c user.name=liblaf -c user.email=30631553+liblaf@users.noreply.github.com \
  -c commit.gpgsign=false commit --quiet --message "${message}"
git -C "${work}" push --quiet origin HEAD:master
echo "${name}: published ${local_version} to the AUR"
