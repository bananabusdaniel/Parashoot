# Parachute

**Hear what Skydive is doing while you work.** ParaShoot is a Mac menu bar app that speaks short updates in English and Hebrew, including when to look at the screen for a decision.

**[Download Standard for Mac · 11.2 MB](https://github.com/bananabusdaniel/Parachute/releases/download/v0.2.2-preview/ParaShoot-0.2.2-standard-arm64-dev.dmg)** · [Release notes](https://github.com/bananabusdaniel/Parachute/releases/tag/v0.2.2-preview) · [Set up Skydive](#set-up-skydive) · [Build Full or Standard](#build-from-source) · [Upgrade](UPGRADE.md)

## Install on a Mac

**Apple Silicon · macOS 14.2+ · ParaShoot 0.2.2**

Spoken commands require Skydive in ChatGPT for Mac. You can test speech independently.

> **Developer preview** · The app in a `-dev.dmg` is ad hoc signed and lacks Apple notarization. If Gatekeeper blocks it, [build from source](#build-from-source) or wait for a notarized release. Leave macOS security protections enabled.

1. [Download the Standard DMG](https://github.com/bananabusdaniel/Parachute/releases/download/v0.2.2-preview/ParaShoot-0.2.2-standard-arm64-dev.dmg) for Mac voices. For Kokoro and Qwen, [build Full from source](#build-from-source).
2. Save the [SHA-256 checksum](https://github.com/bananabusdaniel/Parachute/releases/download/v0.2.2-preview/ParaShoot-0.2.2-standard-arm64-dev.dmg.sha256) beside the disk image. In Terminal, run this command from that folder. Continue only if it prints `OK`.

   ```bash
   shasum -a 256 -c ParaShoot-0.2.2-standard-arm64-dev.dmg.sha256
   ```

3. Open the disk image, drag **ParaShoot** to **Applications**, eject the disk image and launch the app from Applications. Look for the waveform icon in the menu bar.

**Upgrading?** Quit the old copy first. Keep your support folder to reuse settings and models. Coming from 0.1? Replace the old ParaShoot instructions before using voice commands. [Upgrade and rollback guide](UPGRADE.md)

## Try speech first

In the waveform menu, choose **Language → Auto**. Try **Test English** and **בדיקת קול בעברית**. If you need a Hebrew system voice, choose **Set up a Hebrew voice…** and reopen ParaShoot after it downloads.

Press **Control + Option + J**. Check that the focused field says **ParaShoot 0.2.2**, type the following line and press **Return**.

> I found three options. מצאתי שלוש אפשרויות.

The field closes while audio plays. **Control + Option + Period** clears current and queued speech. If either shortcut conflicts with another app, use **Speak text…** or **Stop and clear queue** in the waveform menu.

## Set up Skydive

1. In the waveform menu, choose **Copy Skydive instructions**.
2. In ChatGPT for Mac, open **Skydive settings → Custom instructions**. Merge the [copied text](instructions/Skydive.md) with any preferences you want to keep.
3. Start a new Skydive chat and say **“Use ParaShoot. Open System Settings and tell me what you see without changing anything.”** Then try **“מה מופיע על המסך?”**

The instructions ask Skydive to start each chat silently and send updates through the temporary field only after you opt in. ParaShoot has no microphone listener. For finer control over narration and interruptions, ask Skydive to follow the optional [SKILL.md](instructions/parashoot-voice/SKILL.md).

| Say to Skydive | Manual command in the field | Effect |
| --- | --- | --- |
| “Use ParaShoot” or “Turn on ParaShoot” | `/ps on` | Reset to Mac speech, Auto and 1× speed |
| “Use ParaShoot with Kokoro” | `/ps kokoro` | Select Kokoro for English |
| “Use ParaShoot with Qwen” | `/ps qwen` | Select Qwen for English |
| “Use ParaShoot with the native model” | `/ps native` | Return to Mac speech |
| “Turn off ParaShoot” or “שקט” | `/ps off` | Clear the queue and mute speech while work continues on screen |

These commands leave saved preferences intact. Mute applies to all clients until activation or service restart.

## Optional voices

The [Full source build](#build-from-source) provides two additional English voices. Choose **Voice engine → Kokoro** (about 354 MB) or **Qwen** (about 1.98 GB). Confirm the download and select the engine again once installed. Requesting an uninstalled voice through a session command mutes speech. Use “Turn on ParaShoot” to resume with Mac speech.

In Auto mode, Hebrew always uses a Mac voice. ParaShoot prepares the next phrase during playback and keeps the selected model warm. Switching engines or muting unloads the previous worker and keeps its files on disk. See [voices and setup](docs/engines.md) and [timing and memory checks](docs/testing.md).

## Build from source

Use an Apple Silicon shell running natively, Apple Command Line Tools (`xcode-select --install` if needed), arm64 Python 3.12 (`brew install python@3.12` with Homebrew) and internet access for build dependencies.

```bash
git clone https://github.com/bananabusdaniel/Parachute.git
cd Parachute
```

Quit any running copy, then choose **one** command.

| Edition | Build, test and launch | App to copy into Applications after quitting |
| --- | --- | --- |
| **Full** · Mac, Kokoro and Qwen | `bash scripts/first-run.sh full` | `dist/full/ParaShoot.app` |
| **Standard** · Mac voices | `bash scripts/first-run.sh` | `dist/standard/ParaShoot.app` |

Run `make test` for portable tests or `make dmg` to package Standard. See [packaging and signing](docs/distribution.md) and [third-party components](docs/third-party.md).

## Privacy

Speech synthesis runs on your Mac. ChatGPT and model downloads have separate network requirements. The [local API and CLI](docs/api.md) use a per-user token and connect to `127.0.0.1:8766`. Keep `~/Library/Application Support/ParaShoot/` private. Local timing logs omit spoken text. Review diagnostics before sharing them.

Normal use needs no API key or `.env` file. Keep local build settings in an ignored `.env` and signing credentials in Keychain. Before publishing, review your staged changes and run `python3 scripts/check_public.py`. Keep tokens, certificates, build logs and diagnostic exports private.
