# Testing speech and latency on your Mac

## First session

Open ParaShoot, select the native engine and automatic language detection, and use headphones for the first run. Keep genuine approvals on screen. Work in an empty scratch document so you can spot any misplaced typing.

1. Press Control + Option + J. Confirm that the compact speech input is visible. Enter a harmless sentence and press Return. Check that the document still has its original insertion point and contains no unintended text.
2. Start the passive monitor below. Say “Use ParaShoot” and verify that the menu indicates Mac, Auto and 1×. Ask Skydive to open System Settings and tell you which section is visible without changing anything. Keep your eyes off the screen briefly. Could you follow the outcome and decide what to do next?
3. Ask for three choices on the current page. Interrupt after the first choice. Listen for stale narration or a second voice. Try Control + Option + Period if the spoken interruption does not stop playback. A verbal interruption depends on Skydive recognizing and forwarding the request.
4. Ask in Hebrew, “אילו אפשרויות מופיעות כאן?” Check pronunciation and whether the next English question is answered in English. A missing Hebrew voice must be installed in macOS before the Hebrew path can work.
5. Ask for a visual comparison. Expect a spoken conclusion and a clear cue if you need to look. Check that the notch controls do not cover Skydive or interrupt a typing task.

## Voice switching and silence

Try the short prompt in a new conversation. A regular question should produce no ParaShoot audio. Say “turn on ParaShoot” and listen for a single confirmation. In Full with Kokoro installed, ask “Use ParaShoot with Kokoro model” and check its selection. Start a longer answer, then say “turn off ParaShoot”. A queued phrase must never resume. Test a new question in silence, then say “Use ParaShoot” and verify Mac, Auto and 1× even after using Kokoro. Repeat with Qwen. A missing model should leave speech disabled and show a clear message. No download should start.

For a test isolated from speech recognition, use Control + Option + J and submit each control line separately with Return. Check that your field says ParaShoot 0.2 or newer first. Try `/ps on`, `/ps kokoro`, `/ps qwen`, `/ps native` and `/ps off`. The control text must never be read aloud. Re-enable the default voice with `/ps on` before the audio benchmark.

## Memory when switching engines

Follow [the upgrade guide](../UPGRADE.md) for the process check. Test Qwen to Mac first, then Qwen to Kokoro if both are installed. Verify that switching during a long answer clears the old queue. To compare latency across repeated diagnostic trials, select the engine being measured before starting. One-off overrides are unloaded after use.

## Three ways to gather diagnostics

In Terminal, set the helper path for the installed app in Applications. Adjust this path if you placed the app elsewhere.

```bash
PS_HELPER="/Applications/ParaShoot.app/Contents/Helpers/ParaShootService.app/Contents/MacOS/ParaShootService"
```

**Watch a real session** for three minutes. The monitor polls for new speech jobs. It ignores older work and requests already in progress when it starts. Ctrl+C ends observation early and writes a partial report. Playback continues.

```bash
"$PS_HELPER" diagnostics watch --duration 180
```

**Run a repeatable audio test** with no other requests playing. This explicitly plays four fixed samples aloud in English, Hebrew, longer English, and a mixed-language passage. Stop with Ctrl+C to request cancellation of the current test job. A missing voice or model may cause a failed trial or prevent starting. Inspect the report and the app's voice settings.

```bash
"$PS_HELPER" diagnostics run --backend native --play
```

Repeat with `--backend kokoro` or `--backend qwen` once that engine is available. The recorded backend is the requested engine. Hebrew can use the native voice even when another engine is selected. Keep the voice, rate, power mode and output device consistent. The `--repeat` option repeats **each** sample up to 25 times. One repetition is plenty for the first functional check.

**Export recent jobs** from the current local service metrics file without playing anything. The service must have recorded metrics for this to work. This mode omits resource sampling.

```bash
"$PS_HELPER" diagnostics export --limit 50
```

From a source checkout with Python 3.11 or newer, use `python3 scripts/benchmark.py` in place of `"$PS_HELPER" diagnostics`. Global `--state-dir` and `--port` options precede the subcommand. Pass `--out` followed by a new JSON file path to control where a report is written.

## Read and share a report

Reports go in `~/Library/Application Support/ParaShoot/reports/` by default. To reveal them in Finder, use Go → Go to Folder and paste that path. Review the JSON before sharing it with the coding agent. Only this generated report is needed. Keep service tokens, configuration, raw logs and private content on your machine. This diagnostic tool has no microphone or screen capture and sends no report to a remote service.

| Field | What it measures |
| --- | --- |
| queue_ms | Submission to service worker start |
| first_ready_ms | Submission to the first synthesized clip becoming available |
| first_play_ms | Submission to the first playback process launch signal |
| backend_wall_ms | Worker start to backend return, including playback |
| cancel_ms | Cancellation request at the service to the job ending |
| service_resources | Sampled CPU percentage and resident memory of the service and its live child processes |

The first three measures have the same starting point. Do not add them together. Physical sound may begin later, especially over Bluetooth. The service cannot measure time spent by Skydive thinking, entering text, recognizing an interruption or switching apps. Compare your own perception of response delay, focus recovery, gaps and interruption behavior alongside the report.

The summary groups successful timings by requested backend, language and fixed sample, when known. Cancellation statistics use all available cancellation intervals. The median and maximum are shown whenever data exists. The 95th percentile requires 20 observations per group. A warm model flag in a controlled sample means the service reported it warm before that trial. The first sample can already be warm. Missing timings remain null.

The monitor samples the service and its children approximately every 750 ms. Short processes can be missed, shared memory may be counted twice, CPU can exceed 100% across cores, and detached audio services or hardware accelerators are outside that measurement. A passive watch can miss jobs during a restart or if the service's recent history fills between polls. It reports only jobs completed, cancelled, timed out or failed during the observation window.
