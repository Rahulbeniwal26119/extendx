# Releasing ExtendX

`VERSION` supplies both package versions. The current Android version-code scheme reserves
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
2. Wait for both CI jobs to pass. CI builds the Linux package and a debug APK; the debug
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
