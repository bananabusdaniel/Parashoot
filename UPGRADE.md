# ParaShoot 0.2.2 · Model unloading

The previous build kept the last neural worker until a different neural model actually started. Mac speech and muting could leave the old helper resident. This release schedules cleanup immediately on selection changes, even if you never speak again.

## Install the Standard preview

Use [Releases](https://github.com/bananabusdaniel/Parashoot/releases) to find the Standard disk image for Apple Silicon. This preview uses Mac voices. If you rely on Kokoro or Qwen, use the Full source build below. Before switching to Standard, select Mac speech in your existing app.

The preview uses ad-hoc signing and has no Apple notarization. If macOS blocks it, keep security settings enabled and build from source. Otherwise, quit the old app, keep a backup, drag the new app into Applications, eject the image and launch ParaShoot. Your local settings and models remain in place.

## Build Full beside your current app

1. Keep your installed copy. Use a fresh checkout for this version. Do not copy an older .build or dist directory. Use the same native Apple Silicon Python 3.12 and Apple developer tools as your previous build. The build needs internet access for dependencies.
2. In Terminal, clone into a new folder. If you already have the source open in Terminal, run just the last command.

```bash
git clone --branch v0.2.2-preview --depth 1 https://github.com/bananabusdaniel/Parashoot.git Parashoot-0.2.2
cd Parashoot-0.2.2
bash scripts/first-run.sh full --build-only
```

The build checks a temporary service on a separate port. Your current app can stay open until the new build passes. For a failure, see the local log whose path the script prints under dist/full. Review the log for private paths or package-index details before sharing.

3. Wait for **ParaShoot 0.2.2 (full) passed the build checks**. Quit the old app from its waveform menu. Stop any separately launched development service. Then launch the new build from the same Terminal window.

```bash
open "$PWD/dist/full/ParaShoot.app"
```

4. Press **Control + Option + J** and check the **ParaShoot 0.2.2** footer. Press Escape. The updated app reuses your existing settings, service token and downloaded models in ~/Library/Application Support/ParaShoot. The 0.2 Skydive instructions and skill still work. No settings conversion is needed.

## Verify that the previous process exits

1. In the waveform menu under **Voice engine**, select Qwen. If needed, choose **Warm selected engine**. Wait for **Loaded**. Close and reopen the menu to refresh it. Note Qwen’s process ID (PID) and find the same number in Activity Monitor.
2. From the source folder, run this optional read-only check. It does not speak, change voices, install models or send signals to terminate processes.

```bash
python3.12 -m service.voice_ctl verify-unload
```

3. Once the command prints **Watching**, select **Mac** within 90 seconds. You do not have to speak. The check passes only after the old PID is gone and the local service reports no remaining inactive helper. A service restart makes the result inconclusive. The check allows up to eight seconds after observing the switch.
4. Repeat with Qwen loaded, then switch to an installed Kokoro voice. Only the Kokoro helper should remain after warm-up. Repeat from Kokoro to Mac or turn ParaShoot off with `/ps off`. Test Mac first if you only have Qwen installed. A pass confirms the old process exited. Use **Language → Test English** to check the replacement voice separately.

The child process ID is the direct check for this change. Total system memory can vary for other reasons. A single Qwen process while Qwen is selected is expected. The app keeps the selected model warm to reduce response time. A Hebrew passage, a speed change or a language change does not count as an engine switch.

## What happens to queued audio

- Choosing a different engine through the menu, notch or a session command cancels current and queued speech from the previous selection. The old process must exit before a replacement starts. Downloaded weights stay on disk.
- `/ps native` and `/ps on` return to Mac speech. `/ps off` mutes narration and unloads the model. An unavailable model requested by session command also mutes and unloads. Dismissing a download offer without changing selection leaves the working model alone.
- **Control + Option + Period** cancels speech without turning off the selected voice. Cancelling during active generation can still stop a busy worker. If this happens, the next request reloads it.

## Install or roll back

To keep 0.2.2, quit the preview, move the previous app into a backup folder and copy dist/full/ParaShoot.app to Applications. Launch it there and check **Open at login** if you use that option. Only one app should own the shortcuts and port 8766. To roll back, quit 0.2.2 and reopen the retained copy. Keep the shared support folder intact. If returning to Standard, select Mac speech before quitting Full.
