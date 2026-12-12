# Releasing ExtendX

`VERSION` supplies the Linux and Android package versions. Windows uses
`packaging/windows/VERSION` and independent `windows-vX.Y.Z` tags. The current Android version-code scheme reserves
two digits each for the minor and patch components, so keep each in the range 0–99.

## Local packages

Configure the [release signing key](SIGNING.md), then run:

```bash
./release.sh
```

The `.deb`, signed APK, and `SHA256SUMS` are written to `dist/`. The Linux package is built
on the machine running this command; use the GitHub workflow's Ubuntu 24.04 package for
release distribution. Nothing is uploaded by this command.

For the Android APK alone, run `./release.sh apk`. For a signature recheck, run
`./release.sh verify`.

## GitHub release

1. Update `VERSION`, the README's versioned download links and install command, and add a
   `## X.Y.Z` section to `CHANGELOG.md` (it becomes the release notes). Commit the finished
   changes and push `main`.
2. Wait for all three CI jobs to pass. CI builds the Linux package, Windows installer
   and a debug APK; the debug
   artifact is for testing and is not the signed release APK.
3. Tag that commit and push the tag:

   ```bash
   git tag "v$(cat VERSION)"
   git push origin "v$(cat VERSION)"
   ```

4. The **Release** workflow builds the `.deb` on Ubuntu 24.04 and creates a **draft** release.
5. From the same clean, tagged checkout on your signing machine, run:

   ```bash
   ./release.sh publish
   ```

   This builds and verifies the signed APK, downloads the draft's `.deb`, calculates
   checksums for those exact files, uploads the APK and checksums, and publishes the draft.
   It requires the GitHub CLI (`gh`) with access to the repository.

The publish command requires a draft release and a clean checkout at the matching local
tag. Review the draft before running it. The JKS and passwords stay on your machine.

If the repository is private, release downloads require access to it. Repository visibility
is controlled separately in GitHub settings.

## Windows releases

Windows versions are independent of Linux/Android. Update `packaging/windows/VERSION`,
the `## Windows X.Y.Z` changelog section, and Windows download links when shipping a new
Windows version. Keep Android and Linux links on their actual published versions.

Build locally with `python packaging/windows/build.py`. The installer bundles Python and
FFmpeg and needs pip and Inno Setup 6 on the build machine. See
[Windows installer](BUILDING.md#windows-installer) for staging and portable compiler options.
The installer is currently unsigned; the [Windows setup guide](WINDOWS.md) explains the
SmartScreen and Smart App Control restrictions and the source launch option.

After committing the changes to `main` and waiting for CI to pass, tag that commit:

```bash
git tag "windows-v$(cat packaging/windows/VERSION)"
git push origin "windows-v$(cat packaging/windows/VERSION)"
```

The **Windows release** workflow checks the Windows version, runs the host tests, builds
and tests the installer, and creates a draft with the EXE, `SHA256SUMS` and `WINDOWS.md`.
Review the files and publish with:

```bash
gh release edit "windows-v$(cat packaging/windows/VERSION)" --draft=false --latest=false
```

`--latest=false` keeps the existing Linux/Android release as the repository's generic
latest release. Windows download links point directly to the Windows tag. This release
does not need an Android signing key or change the published Android APK.
