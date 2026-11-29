#!/usr/bin/env bash
# Apply only complete tested recipes from the merged artifact download.
set -euo pipefail
shopt -s nullglob

artifacts=("${RUNNER_TEMP:?}"/packages/package-*)
if ((${#artifacts[@]} == 0)); then
  echo "No tested package artifacts found in $RUNNER_TEMP/packages" >&2
  exit 1
fi

names=()
for artifact in "${artifacts[@]}"; do
  name=${artifact##*/package-}
  if [[ -L $artifact || ! -d $artifact || ! -f "$artifact/PKGBUILD" || ! -s "$artifact/PKGBUILD" || ! -f "$artifact/.SRCINFO" || ! -s "$artifact/.SRCINFO" ]]; then
    echo "$artifact: expected PKGBUILD and .SRCINFO" >&2
    exit 1
  fi
  if [[ ! $name =~ ^[a-z0-9@_+][a-z0-9@._+-]*$ || ! -d "packages/$name" ]]; then
    echo "$name: no package directory in the checkout" >&2
    exit 1
  fi
  names+=("$name")
done

for name in "${names[@]}"; do
  rm -rf -- "packages/$name"
  mkdir -p "packages/$name"
  cp -a "$RUNNER_TEMP/packages/package-$name/." "packages/$name/"
done

changed=false
if [[ -n $(git status --porcelain --untracked-files=all -- packages) ]]; then
  changed=true
fi

{
  printf 'names=%s\n' "${names[*]}"
  printf 'changed=%s\n' "$changed"
} >> "${GITHUB_OUTPUT:?}"
