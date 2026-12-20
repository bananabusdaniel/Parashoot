# Local speech service

ParaShoot's menu app, local scripts, and any authorized local tool use the same queue. No speech backend is selected or installed over the network when a job arrives. The default engine uses macOS speech. Neural engines require their own optional runtimes and locally installed weights.

## Test from source

Use Python 3.11 or newer. Start the service once from the project root. Skip this command if the app is already running its own service.

```bash
python3 -m service.voice_server --warm
```

Use a second shell for the checks below. Each speak command reads plain text from stdin and returns when the request is queued. Pause between checks to hear each utterance, and try the interrupt variant during existing speech.

```bash
python3 -m service.voice_ctl health
python3 -m service.voice_ctl status
printf '%s' 'I found three options.' | python3 -m service.voice_ctl speak
printf '%s' 'מצאתי שלוש אפשרויות.' | python3 -m service.voice_ctl speak --language he
printf '%s' 'I will check that instead.' | python3 -m service.voice_ctl speak --interrupt
python3 -m service.voice_ctl cancel --all
python3 -m service.voice_ctl settings --language auto --rate 1.0
```

Use `python3 -m service.voice_ctl job JOB_ID` to check the outcome. Switch to an installed engine with `settings --backend kokoro` or `settings --backend qwen`. Preload the currently selected engine with `warm`. Use `speak --backend native` for a single system-voice request. The settings command persists only the options you specify. Changing the backend cancels old jobs. Speed and language edits affect future jobs.

The app bundle contains a matching CLI. The following example assumes ParaShoot is installed in /Applications.

```bash
helper="/Applications/ParaShoot.app/Contents/Helpers/ParaShootService.app/Contents/MacOS/ParaShootService"
"$helper" ctl status
printf '%s' 'Your report is ready.' | "$helper" ctl speak
```

A direct programmatic integration requires a caller on the same Mac, under the same account. These shell examples are for local testing. A graphical agent can submit short messages through the app's compact entry window. Keep credentials out of instructions and screens.

## Authorization and data

The server accepts HTTP only on 127.0.0.1, port 8766 by default. Every endpoint requires `Authorization: Bearer <token>`. The CLI reads the private service-token file from ~/Library/Application Support/ParaShoot. Never share that file. HTTP clients should disable proxies and redirects, use the literal loopback address, and send JSON bodies with explicit Content-Length. Browser-originated requests carrying Origin are rejected. Keep the port local.

Only one process may own the same service data directory. Both CLI and service accept global `--state-dir PATH` and `--port PORT` for isolated development. Use a new directory or one already private to your account with mode 0700. The native app expects defaults.

The service uses a 0600 token, a 0600 settings file and, unless `--no-telemetry` is passed to the server, a rotating service-metrics.jsonl file. The current log rotates at approximately 1 MB, retaining one previous file. These logs are local. They contain timing data, counts, engine identifiers, job IDs and bounded error codes. They omit utterances, voice overrides, credentials and exception details. Speech necessarily exists in memory while being processed. Review any export before sharing it.

## HTTP contract

| Method | Path | JSON request | Success |
| --- | --- | --- | --- |
| GET | /health | — | 200, ok, version 1, service parashoot |
| GET | /status | — | 200, enabled, engine readiness, active, queued and recent jobs, settings, service_pid |
| GET | /jobs/ID | — | 200, job |
| POST | /speak | text and optional backend, language, voice, rate, interrupt | 202, job |
| POST | /warm | empty object or backend | 202, job |
| POST | /session | enabled and optionally backend when enabling | 200, enabled, effective settings and affected job IDs |
| POST | /settings | any of default_backend, language, rate | 200, effective settings and enabled |
| POST | /cancel | id or all set to true | 200, affected IDs |

Example request body with automatic language routing and stale speech replacement.

```json
{"text":"I found a new result.","language":"auto","backend":"native","interrupt":true}
```

Valid engines are native, kokoro and qwen. Languages are auto, en and he. Rate is a number from 0.7 to 1.5. A voice override is optional and engine-specific. The queue accepts up to 12 waiting jobs and one running job. Each request is limited to 2,000 Unicode characters of speech and 32,768 bytes of JSON. For /speak, invalid or unavailable requests fail before any superseding cancellation. A valid interrupt requests cancellation of the running job, removes old queued speech and places the new job next. The serial worker waits for the engine to finish handling cancellation before beginning the new job. Interrupting speech does not stop the agent's task.

Success returns a JSON object with ok true. Errors return ok false and a short error code. Typical errors include HTTP 400 invalid parameters, 401 unauthorized, 403 forbidden origin or host, 404 missing job, 429 queue full and 503 engine unavailable. Only jobs accepted with HTTP 202 appear in job history. The server retains up to 64 finished jobs in memory, oldest first. A queued warm-up shares the same worker as ordinary speech.

## Narration sessions

Skydive starts with narration off in its instructions. The service itself accepts direct app, menu and CLI speech requests on a fresh launch. Its authenticated /session endpoint controls the shared queue for the running service.

- Send `{"enabled":true}` to start with the Mac voice. Send `{"enabled":true,"backend":"kokoro"}` or `{"enabled":true,"backend":"qwen"}` to select an installed neural engine. Each start or switch cancels older jobs and uses automatic language routing and 1.0× speed.
- Send `{"enabled":false}` to cancel all queued and active work and mute the running service. Both /speak and /warm then return HTTP 409 with `speech_disabled`, including requests with an engine override. Only enabling a session or restarting the service lifts this mute.
- A recognized but unavailable engine selection cancels existing speech, leaves the service muted and returns HTTP 503 with `backend_unavailable`. Check /status for `enabled` and the engine's availability reason. An unknown backend or malformed session request returns HTTP 400 and leaves the current session unchanged.
- Session commands never rewrite settings.json. An explicit /settings change applies immediately to future jobs and saves only the preferences edited. For example, changing speed while using a temporary voice preserves the earlier saved voice. Muting restores the stored preferences in memory while preventing speech. A restart clears session state and loads saved defaults.

The bundled helper also accepts `ctl session on`, `ctl session native`, `ctl session kokoro`, `ctl session qwen` and `ctl session off`. Use `ctl status` to inspect the resulting state. Keep speech text separate from control commands. An HTTP /speak payload is always treated as spoken text.

## Inspect neural processes

Each backend object in /status includes `worker_pid` (the live child process ID or null) and `unloading`. The Mac voice has no persistent worker. A warm flag describes readiness. A PID may appear while a model is loading. The top-level `release_pending` stays true while the service schedules or performs cleanup. A successful settings or session response confirms the selection, and cleanup proceeds through the queue before the next job can start.

Changing the effective default backend through /settings cancels stale audio and queued jobs. Switching through /session, muting, or requesting an unavailable model through /session also schedules cleanup. Changing speed or language keeps a ready selected worker. A temporary /speak or /warm override can use a different helper for the request and immediately queued work. Only the selected model stays resident afterward. For persistent warm-up, select the backend first, then submit /warm.

Run `python3.12 -m service.voice_ctl verify-unload` from the project folder while Qwen or Kokoro is loaded. The equivalent bundled command is `"$helper" ctl verify-unload`. It polls the authenticated status endpoint, checks the former PID independently and refuses to count a service restart as a successful switch. It does not submit speech or settings changes. Exit 0 means the observed helper exited, 1 means release could not be verified within the post-switch window and 2 indicates an inconclusive check or setup issue.

## Interpreting timing

Jobs pass from queued to running and can enter cancelling before reaching completed, failed, cancelled or timed_out. Failed jobs carry an error_code. A 300-second service deadline requests cooperative cancellation, with separate timeouts inside the engines. The server cannot guarantee an exact acoustic stop time.

| Field | Meaning |
| --- | --- |
| queue_ms | Time from acceptance to worker start |
| first_ready_ms | Time from acceptance to the engine's first audio-ready event, if provided |
| first_play_ms | Time from acceptance to first playback launch, if provided |
| backend_wall_ms | Time from worker start until engine return, including playback and cleanup |
| cancel_ms | Time from cancellation request to completed engine cancellation |

The first-play value is a playback-launch estimate. Neither microphone capture nor actual sound at the listener is measured. Missing values remain null. Use engine status to distinguish a loaded model from an available runtime. A successful health check only confirms the service responds.
