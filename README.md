<div align="center" markdown>

![AUR packages](https://socialify.git.ci/liblaf/aur/image?description=1&forks=1&issues=1&language=1&name=1&owner=1&pattern=Transparent&pulls=1&stargazers=1&theme=Auto)

[![AUR](https://github.com/liblaf/aur/actions/workflows/aur.yml/badge.svg)](https://github.com/liblaf/aur/actions/workflows/aur.yml)

</div>

AUR packages maintained by `liblaf`. GitHub Actions checks for updates and
publishes `faceform-wrap` and `mihomo-smart-bin` daily. The maintainers publish
`manggo` manually.

| Package                                                                 | Description                                              | Architectures      |
| ----------------------------------------------------------------------- | -------------------------------------------------------- | ------------------ |
| [faceform-wrap](https://aur.archlinux.org/packages/faceform-wrap)       | Topology transfer tool that fits a base mesh to 3D scans | x86_64             |
| [manggo](https://aur.archlinux.org/packages/manggo)                     | Desktop translation and screenshot OCR assistant         | x86_64, aarch64    |
| [mihomo-smart-bin](https://aur.archlinux.org/packages/mihomo-smart-bin) | Mihomo with the Smart policy group and LightGBM model    | x86_64 (x86-64-v3) |

```bash
paru -S faceform-wrap manggo mihomo-smart-bin
```

Faceform Wrap and Manggo are closed source, so their names have no `-bin`
suffix, following the [non-free package guidelines]. Mihomo is open source and
these are prebuilt binaries, so the package takes the `-bin` suffix.

[non-free package guidelines]: https://wiki.archlinux.org/title/Nonfree_applications_package_guidelines

Command names follow upstream, including capitalization and suffixes. Faceform
Wrap provides `Wrap.sh` and `WrapCmd.sh` on `PATH`; its desktop entry uses `Wrap.sh`.
Manggo's command is `manggo`.

## Layout

- `packages/<name>/`: exactly the files published to the AUR, with the package
  sources licensed under [0BSD](https://wiki.archlinux.org/title/AUR_submission_guidelines).
- `scripts/update.py`: finds the latest upstream release, then rewrites
  `pkgver` (and any release-specific variables), checksums, and `.SRCINFO`.
- `scripts/build.sh`: the same lint, build, install and smoke-test steps for
  local Docker builds and GitHub Actions. It calls `scripts/smoke.sh` to check
  the installed package as an unprivileged user.
- `scripts/stage-package.sh` and `scripts/apply-packages.sh`: stage tested
  recipes from build jobs and apply complete artifacts in the release job.
- `scripts/publish.sh`: pushes a package to the AUR if it differs. It refuses
  to overwrite a newer version pushed by a co-maintainer.
- `tests/`: offline unit tests for release discovery, artifact handoff, and AUR
  publishing.
- `.github/workflows/aur.yml`: runs daily, on pushes, and on pull requests.

## Workflow

Each package in the workflow matrix builds in a clean Arch Linux container
and gets a smoke test after installation. Scheduled and manual runs check
upstream first. Pushes and pull requests build recipes as committed, except
`mihomo-smart-bin`, which always refreshes against its rolling `Prerelease-Alpha`
tag. On `main`, every package that builds and passes its tests is pushed to the
AUR. Updated recipes are then opened as an automerge pull request back to this
repository and approved by the `approve` job. One failing package does not block
the others.

To pause upstream checks, builds, AUR publishing, and update pull requests,
disable the workflow. Re-enable it to resume.

```bash
gh workflow disable aur.yml --repo liblaf/aur
gh workflow enable aur.yml --repo liblaf/aur
```

Disabling the AUR workflow also pauses package builds for pushes and pull
requests. After re-enabling, the next run on `main` publishes pending changes
to packages in the matrix.

Publishing uses the `AUR_SSH_PRIVATE_KEY` secret in the `aur-publish`
environment. The matching public key is
[`.config/aur-actions-key.pub`](.config/aur-actions-key.pub). Approving update
pull requests uses the `APP_CLIENT_ID` variable and `APP_PRIVATE_KEY` secret in
the `approve` environment.

## Local tasks

Tasks are defined in [`.config/mise.toml`](.config/mise.toml). Updates and lint
need Arch Linux with `pacman-contrib` and optionally `namcap`. Docker builds
mount the checkout read-only and cache downloads in
`${XDG_CACHE_HOME:-$HOME/.cache}/aur-sources`.

```bash
mise run update [package]...  # check upstream and update recipes
mise run lint                 # .SRCINFO, namcap, ShellCheck, actionlint, tests
mise run build <package>      # clean build, namcap, install, smoke test
mise run publish              # trigger the GitHub workflow
```

For Manggo, `mise run update manggo` and `mise run build manggo` work locally.
`mise run publish` excludes it.

To change a recipe by hand, edit `PKGBUILD`, bump `pkgrel` if users need
to rebuild, run `mise run srcinfo`, and open a pull request with signed commits
targeting `main`.

## License

Package sources are 0BSD (see each package's `LICENSE`); the repository
tooling is MIT ([LICENSE](LICENSE)).
