# Speech engines and bilingual playback

ParaShoot starts with the Mac speech engine. English messages go to the selected engine. In Auto mode, Hebrew script uses an installed Hebrew Mac voice even when the selected English engine is Kokoro or Qwen. The app checks all spans before it starts a message. A missing Hebrew voice produces `hebrew_voice_missing` so you can correct the setup without hearing a partial answer.

| Engine | English voice | Hebrew voice | Explicit model download |
| --- | --- | --- | --- |
| Mac | Samantha if present, otherwise another installed English voice | Carmit if present, otherwise an installed Hebrew voice | No separate ParaShoot model |
| Kokoro | `af_heart` with Kokoro ONNX 1.0 | Mac | About 354 MB |
| Qwen | `Ryan` with Qwen3-TTS 0.6B CustomVoice, 8-bit MLX | Mac | About 1.98 GB including speech tokenizer |

Model sizes exclude the Python runtimes and the macOS voice files. Native and neural speech use the current system output device. Use headphones for your first test to reduce feedback into Skydive.

## Set up voices

1. In macOS System Settings, open Accessibility → Read & Speak and manage system voices. Download an English and a Hebrew voice if necessary. Wait for both to finish, then relaunch ParaShoot to refresh the installed voice list. Developers can inspect the list with `/usr/bin/say -v '?'`.
2. Test **English**, **Hebrew** and a sentence containing both. For example, speak “The document is ready. אפשר להמשיך לעבוד.” Auto mode uses script changes to choose a voice. Short English names embedded in Hebrew may cause an audible change of voice or a brief gap. Use a language override when the whole passage should use the same language. A forced English setting expects English text.
3. The full Mac build offers explicit neural model downloads in the app. After download, select the engine and warm it before measuring. The standard build supports the system voices. Model installation and speech are separate operations. Ordinary speech does not fetch weights.

### Running from source

Use a native Apple Silicon Python 3.12. The developer installer creates a separate environment for each requested model at `~/Library/Application Support/ParaShoot/runtimes/<engine>`. It neither installs nor starts another Mac application. Run only the installer for the model you want.

```bash
bash scripts/install-model.sh kokoro
bash scripts/install-model.sh qwen
```

To use an alternate Python, set `PARASHOOT_PYTHON` to its executable. The installer also accepts `PARASHOOT_STATE_DIR` to match a custom service `--state-dir`. An app bundle loads its packaged, signed helper paths. A developer environment can instead set `PARASHOOT_KOKORO_WORKER` or `PARASHOOT_QWEN_WORKER` to an absolute trusted worker executable. Each helper receives its engine name and the installed model directory.

Developers can test the same running service with the bundled CLI. Submit one example at a time, and check status before switching.

```bash
python3 service/voice_ctl.py status
printf '%s' 'The results are ready.' | python3 service/voice_ctl.py speak --backend native
printf '%s' 'בדיקת קול. אפשר להמשיך לעבוד.' | python3 service/voice_ctl.py speak --backend native
printf '%s' 'The results are ready. הכל מוכן.' | python3 service/voice_ctl.py speak --backend kokoro
python3 service/voice_ctl.py cancel --all
```

A developer can override a voice via `--voice`. Use an installed system voice name for native, an English Kokoro ID such as `af_heart`, or a Qwen preset such as `Ryan`. The rate multiplier ranges from 0.7 to 1.5. Kokoro and macOS adjust the synthesis rate. Qwen adjusts the player rate, which may alter pitch. `--language he` forces all text to native Hebrew. The chosen backend must be installed to submit a job under its name.

## Playback and timing

The service processes one speech job at a time. It splits the text on sentence boundaries, or near word boundaries in longer sentences. One generator renders phrases sequentially and one audio player plays the previous phrase during synthesis. A bounded queue holds one prepared phrase while another may be rendering. Playback stays in order. Each clip currently launches a new `afplay` process, so the first real Mac benchmark should check for gaps.

Warm-up runs the selected neural model with a short sample and discards the output. A selected worker stays loaded between requests for low latency. On an engine change the service cancels old speech and requests teardown immediately. It waits for the previous neural helper to exit before starting another one. Returning to Mac speech or muting releases the worker even without another request. Hebrew segments within a neural voice session use system speech while the selected neural helper stays warm. Reopen the Voice engine menu to see the current PID or follow the [live verification steps](../UPGRADE.md). Stopping a job cancels queued output and terminates current playback. Interrupting active generation can also unload the worker, incurring a cold start later. The engine only learns about a spoken interruption when Skydive sends a stop or replacement command. ParaShoot does not access the microphone.

The service emits `audio_ready` once the first complete clip is present and `playback_started` when it launches the first audio player. Neither metric includes Skydive's thinking time or measures the exact moment sound reaches your ear. Short fixed samples, sustained speech and interruptions all require testing on a Mac.

## Storage and model sources

The explicit installer fetches data from fixed HTTPS sources, stages it in a private directory, checks the four large weight files against the upstream SHA-256 digests and publishes the model directory only on success. Qwen's small tokenizer and JSON assets are pinned by repository revision. The installer saves a local digest receipt for the downloaded files. Python environment dependencies come from pip when installing from source. Speech workers use offline model settings and local paths. They receive text through a private pipe. Temporary AIFF/WAV clips live in a private system temporary directory during playback and are removed in normal completion and cancellation paths. A hard crash could leave temporary clips.

- [Kokoro model and voice files](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.1) and [Kokoro ONNX runtime](https://pypi.org/project/kokoro-onnx/0.6.1/)
- [MLX Qwen3-TTS 0.6B CustomVoice, pinned revision](https://huggingface.co/mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-8bit/tree/049ef77fe8816b536193c0c25f9a214d17921282) and [MLX Audio runtime](https://pypi.org/project/mlx-audio/0.6.12/)

The engine code is independent of Jarvis. The original project's sentence-by-sentence playback concept informed the design. This project uses its own routing, worker protocol, cancellation and diagnostics.
