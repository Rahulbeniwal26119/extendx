# Releasing ExtendX

`VERSION` supplies the Linux, Windows and Android package versions. The current Android
version-code scheme reserves two digits each for the minor and patch components, so keep
each in the range 0–99.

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

On Windows, build `dist\ExtendX-Setup-<version>.exe` with
`python packaging\windows\build.py`. It bundles Python and FFmpeg and needs pip and
Inno Setup 6 on the build machine. See [Windows installer](BUILDING.md#windows-installer)
for staging and portable compiler options. The installer is currently unsigned.

## GitHub release

1. Update `VERSION`, the README's versioned download links and install command, and add a
   `## X.Y.Z` section to `CHANGELOG.md` (it becomes the release notes). Commit the finished
   changes and push `main`.
2. Wait for all three CI jobs to pass. CI builds the Linux package, Windows installer and
   a debug APK; the debug artifact is for testing and is not the signed release APK.
3. Tag that commit and push the tag:

   ```bash
   git tag "v$(cat VERSION)"
   git push origin "v$(cat VERSION)"
   ```

4. The **Release** workflow builds the `.deb` on Ubuntu 24.04 and the Windows `.exe` on
   Windows. Once both builds pass, it creates a **draft** release with both packages and
   their `SHA256SUMS`.
5. From the same clean, tagged checkout on your signing machine, run:

   ```bash
   ./release.sh publish
   ```

   This builds and verifies the signed APK, downloads the draft's `.deb` and Windows
   `.exe`, calculates checksums for all three exact files, uploads the APK and checksums,
   and publishes the draft. Both desktop packages must be present before publishing.
   It requires the GitHub CLI (`gh`) with access to the repository.

The publish command requires a draft release and a clean checkout at the matching local
tag. Review the draft before running it. The JKS and passwords stay on your machine.

### Desktop releases using an existing Android companion

When the desktop host remains compatible with the existing Android release, a desktop-only
release can ship the new Windows installer and Linux package without a new APK. Keep the
Android download links on its actual signed version, identify that version in the
changelog/release notes, and state that source-only Android changes are awaiting a future
signed Android release. Never rename an older APK to the new version or replace the
project's signing key.

After all three CI jobs and the tagged Release workflow pass, review the draft's `.exe`,
`.deb`, checksums and notes. Publish that draft with
`gh release edit "v$(cat VERSION)" --draft=false --latest`. Do not use `./release.sh publish`
for this case: that command deliberately requires a newly built, signed APK.

If the repository is private, release downloads require access to it. Repository visibility
is controlled separately in GitHub settings.
