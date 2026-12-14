#!/usr/bin/env bash
# Quick checks for an installed package. Run as root after `pacman -U`.
set -euo pipefail

as_user() { runuser -u nobody -- env -i PATH=/usr/bin HOME=/tmp LANG=C.UTF-8 "$@"; }

check_launcher() {
  local launcher_path
  # shellcheck disable=SC2016
  launcher_path=$(as_user sh -c 'command -v "$1"' _ "$1")
  as_user test -x "${launcher_path}"
  printf '%s -> %s\n' "${launcher_path}" "$(readlink -f "${launcher_path}")"
}

check_license() {
  local file found=0
  local -a files
  mapfile -d '' files < <(find "/usr/share/licenses/$1" -mindepth 1 \( -type f -o -type l \) -print0)
  wait "$!"
  for file in "${files[@]}"; do
    as_user test -r "${file}"
    as_user test -s "${file}"
    found=1
  done
  if ((found == 0)); then
    echo "$1: no readable license files in /usr/share/licenses/$1" >&2
    return 1
  fi
}

no_missing_libraries() {
  local lib_path='' file headers output checked=0
  local -a files
  if [[ ${1:-} == '--library-path' ]]; then
    lib_path=${2:?missing library path}
    shift 2
  fi
  mapfile -d '' files < <(find "$@" -type f \( -perm -u+x -o -name '*.so*' \) -print0)
  wait "$!"
  for file in "${files[@]}"; do
    [[ $(od -An -tx1 -N4 "${file}") == ' 7f 45 4c 46' ]] || continue
    headers=$(readelf --program-headers "${file}")
    [[ $headers == *DYNAMIC* ]] || continue
    checked=$((checked + 1))
    if [[ -n $lib_path ]]; then
      output=$(as_user ld.so --library-path "${lib_path}" --list "${file}")
    else
      output=$(as_user ldd "${file}")
    fi
    if grep -F '=> not found' <<< "${output}"; then
      echo "Missing libraries for ${file}" >&2
      return 1
    fi
  done
  if ((checked == 0)); then
    echo "No dynamically linked ELF binaries checked in: $*" >&2
    return 1
  fi
}

name=${1:?package name required}
case "${name}" in
  faceform-wrap | manggo | mihomo-smart-bin) ;;
  *)
    echo "No smoke test for ${name}" >&2
    exit 1
    ;;
esac

pkgver=$(sed -n 's/^\tpkgver = //p' "packages/${name}/.SRCINFO")
if [[ -z $pkgver || $pkgver == *$'\n'* ]]; then
  echo "${name}: invalid pkgver in .SRCINFO" >&2
  exit 1
fi

case "${name}" in
  faceform-wrap)
    for launcher in Wrap.sh WrapCmd.sh; do
      check_launcher "${launcher}"
    done
    check_license "${name}"
    output=$(cd /tmp && as_user QT_QPA_PLATFORM=offscreen WRAPCMD_NO_OPENGL=1 WrapCmd.sh --version 2>&1)
    echo "${output}"
    [[ ${output} == *"Wrap ${pkgver}"* ]]
    [[ ${output} != *"Could not find platform"* ]]
    # Executables and Python stdlib extensions must resolve bundled libs via RPATH.
    no_missing_libraries /usr/lib/faceform-wrap/{Wrap,WrapCmd,WrapServer}
    no_missing_libraries /usr/lib/faceform-wrap/lib/python*/lib-dynload
    # Plugins inherit the executables' $ORIGIN/lib DT_RPATH at runtime.
    no_missing_libraries --library-path /usr/lib/faceform-wrap/lib /usr/lib/faceform-wrap/plugins
    ;;
  manggo)
    check_launcher manggo
    check_license "${name}"
    as_user test /usr/bin/manggo -ef /usr/lib/manggo/manggo
    grep -Fxq 'Exec=/usr/bin/manggo' /usr/share/applications/manggo.desktop
    output=$(as_user manggo --version)
    echo "${output}"
    [[ ${output} == *"Manggo ${pkgver}"* ]]
    no_missing_libraries /usr/lib/manggo
    ;;
  mihomo-smart-bin)
    check_launcher mihomo
    commit=$(sed -n 's/^\tpkgver = .*\.g//p' "packages/${name}/.SRCINFO")
    if [[ -z $commit || $commit == *$'\n'* ]]; then
      echo "${name}: invalid commit in .SRCINFO" >&2
      exit 1
    fi
    output=$(as_user mihomo -v)
    echo "${output}"
    [[ ${output} == *"alpha-smart-${commit}"* ]]
    as_user test -r /etc/mihomo/Model.bin
    as_user test -s /etc/mihomo/Model.bin
    ;;
esac
echo "${name} ${pkgver}: smoke test passed"
