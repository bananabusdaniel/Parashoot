# Building a Mac download

The first target is Apple Silicon, with an app deployment target of macOS 14.2. Using Skydive requires the additional [ChatGPT desktop prerequisites](https://learn.chatgpt.com/docs/features/skydive). The app hosts the keyboard shortcuts and notch panel directly in the signed-in Mac session. A nested service handles scheduling and audio. Each heavier model has a separate runtime so it can be loaded only when selected. All communication during playback stays on this Mac.

## Developer builds

Use a native Apple Silicon shell, current Xcode or Xcode Command Line Tools, Python 3.12 for arm64 and an internet connection for build dependencies. Set PARASHOOT_PYTHON to the Python executable if needed. Use a folder you own. The first build installs its dependencies under .build and can take several minutes.

| Command | Result |
| --- | --- |
| `make test` | Portable tests, no playback, Python 3.11+ |
| `bash scripts/first-run.sh full --build-only` | Check the Full build without launching it or replacing Standard |
| `bash scripts/first-run.sh` | Test, compile and open the standard app |
| `make dmg` | Standard development disk image in dist/standard |
| `make dmg FLAVOR=full` | Development disk image in dist/full, including Kokoro and Qwen runtimes |
| `make release` | Signed and notarized standard disk image using the credentials below |

### Public developer preview

The Standard preview uses ad-hoc signing, with no Apple notarization. macOS can block downloaded copies. Keep macOS protections enabled and build locally if the preview is blocked. The public preview includes the Mac speech service. Build Full from source for the optional Kokoro and Qwen helpers. Review [the extra native components](third-party.md) before redistributing a Full binary.

The [Mac workflow](../.github/workflows/mac.yml) builds Standard on main and pull requests. To check Full, run the workflow manually and choose **full** with publication off. Temporary test artifacts expire in seven days.

The initial release commit titled `Release ParaShoot 0.2.2 preview` on main triggers publication after the checks pass. To publish a new version manually, update the app version, select **Build ParaShoot for Mac** on main, choose **standard**, and enable **Publish a Standard preview**. The publisher runs separately with a short-lived GitHub token and no source checkout. It compares the checksum, publishes the exact .dmg and .dmg.sha256 as a prerelease at `v<version>-preview`, then downloads both to verify them. Existing releases are never overwritten. No signing secrets are required for a preview.

### Local settings and release checks

There is no shared API key. The service creates a personal token in the support directory on first launch. Keep it there. You may copy `.env.example` to `.env` for local build settings. Only source an environment file you created and reviewed. Private keys and notary credentials stay in Keychain.

```bash
# Optional, from the root of a checkout
cp -n .env.example .env
# Edit .env first and quote any values with spaces
set -a
source .env
set +a
```

Before pushing, run `git diff --cached` and `python3 scripts/check_public.py` after staging. The check scans the full index for common secrets, ignored files and unexpected binary content. It cannot identify every private value or clean old commits. Always review the actual files you are publishing. Keep reports, logs, model caches and signing material out of issues and release attachments.

The build checks Swift compilation, real service startup from the bundle, token authentication, diagnostic command loading, engine discovery and code signatures. The full build also imports each worker's dependencies offline. For the actual voice tests, follow [testing.md](testing.md). A GitHub runner cannot confirm that the listener hears audio or that Skydive reliably submits text.

### Qwen metadata compatibility

Starting with 0.2.1, the Full build prepares Qwen first. The script packaging/qwen_tools.py runs only under the private Qwen interpreter. It installs [pip 26.3.1](https://pypi.org/project/pip/26.3.1/) and [packaging 26.3](https://pypi.org/project/packaging/26.3/) in a separate step. This lets pip use its updated internal parser for the subsequent [MLX Audio 0.6.12](https://pypi.org/project/mlx-audio/0.6.12/) resolution, and gives PyInstaller a compatible standalone parser for recursive metadata collection. Both parsers are tested against the extras that failed on 0.2.0. No music or video extras are installed. The developer-only Qwen installer shares the same bootstrap. The other virtual environments are independent.

## Packaging for other people

1. Review the resolved packages and [third-party notes](third-party.md). Capture the resolved requirements in .build for the approved build. Test the full dependency set separately before distributing it. The installer currently resolves transitive packages at build time.
2. On a trusted release Mac, install your Developer ID Application identity, including its private key, in Keychain. Create a notarytool Keychain profile through Apple's interactive prompt. Keep signing material out of the project, shell history, chat, and CI logs.
3. Set the two environment values and build. Replace the example names with the certificate display name and the saved profile name.

```bash
xcrun notarytool store-credentials ParaShoot
export PARASHOOT_SIGN_IDENTITY='Developer ID Application: Example Name (TEAMID)'
export PARASHOOT_NOTARY_PROFILE=ParaShoot
make release
```

The script signs the nested helper code, signs the app with hardened runtime and timestamp, builds a compressed disk image with an Applications link, signs that image and submits it to Apple. It requires an Accepted result, staples and validates the ticket on the image, runs a policy assessment and writes a SHA-256 checksum. Raw submission results stay under dist. A release attempt sends the built DMG to Apple for notarization. Nothing is posted to GitHub Releases by these commands.

4. Use a separate Mac account or a clean Mac with no Python tooling. Download the candidate through a browser from a private staging location, verify its checksum, open the DMG, drag ParaShoot to Applications and launch it. Verify the normal macOS trust flow, including after ejecting the disk image. Verify the app on a standard user account, offline after setup, with VoiceOver off and on, after sleep, with external displays, and at login if enabled.
5. Test spoken English, Hebrew, a longer narration and a mid-sentence stop. Verify that a missing Hebrew voice is clearly reported and that no neural files download until requested. Test upgrading from an older build and switching Full to Standard. Check that a missing neural runtime falls back to Mac speech on launch and displays Mac as selected.
6. Only after these checks, publish the release DMG and its checksum using your chosen channel. An end user needs the release DMG, any missing system voices and the Skydive instructions. No Docker, Terminal, pip, or developer tooling is part of the intended release installation.

Apple references include [Developer ID](https://developer.apple.com/developer-id/) and [notarizing macOS software](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution).

## Upgrade or uninstall

Quit the menu app before replacing it in Applications. Settings and downloaded model files are outside the bundle. To remove the app, disable Open at login in ParaShoot, quit and move the app to Trash. Remove the ParaShoot instructions from ChatGPT. If you also want to remove downloaded models, settings, reports and the service token, review the folder at ~/Library/Application Support/ParaShoot in Finder before deleting it. The app's display preferences are stored in the com.parashoot.voice defaults domain.
