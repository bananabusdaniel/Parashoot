"""Low-latency local speech engines. No downloads and no shell interpolation."""
from __future__ import annotations
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable

if __package__:
    from . import model_assets
else:
    import model_assets

ERROR_CODES = frozenset("""
cancelled invalid_text invalid_voice invalid_language invalid_rate unknown_engine
engine_unavailable hebrew_voice_missing english_voice_missing model_missing runtime_missing
worker_failed worker_timeout synthesis_failed playback_failed service_closed
""".split())
SAY = "/usr/bin/say"
PLAYER = "/usr/bin/afplay"
ENGINES = ("native", "kokoro", "qwen")
POLL = 0.020


class SpeechError(Exception):
    def __init__(self, code: str):
        self.code = code if code in ERROR_CODES else "synthesis_failed"
        super().__init__(self.code)


@dataclass(frozen=True)
class Phrase:
    language: str
    text: str


def _phrases(text):
    """Short natural first phrase, then sentence groups. Don't split decimals or abbreviations."""
    current = ""
    first = True
    for token in text.split():
        if current and len(current) + len(token) + 1 > (95 if first else 200):
            yield current
            first = False
            current = ""
        current = f"{current} {token}".strip()
        if re.search(r'[.!?…;:](?:[”"\)\]]+)?$', token) or (
            token.endswith(",") and len(current) >= (30 if first else 95)
        ):
            if re.fullmatch(r"(?i:mr|ms|mrs|dr|prof|e\.g|i\.e|[A-Z])\.", token):
                continue
            yield current
            first = False
            current = ""
    if current:
        yield current


def split_text(text: str, language: str = "auto") -> list[Phrase]:
    """Script changes keep subsequent lines and embedded product names intelligible."""
    if language not in ("auto", "en", "he"):
        raise SpeechError("invalid_language")
    if not isinstance(text, str) or not text.strip() or len(text) > 8000 or any(
        ord(c) < 32 and c not in "\n\r\t" for c in text
    ):
        raise SpeechError("invalid_text")
    # The native synthesizer interprets double-square-bracket commands.
    text = re.sub(r"[\[\]]{2,}", " ", text)
    pieces = []
    for sentence in _phrases(text):
        # Attach numbers and punctuation to the preceding script. Treat
        # nikud, Hebrew punctuation and apostrophes as part of that script.
        if language != "auto":
            pieces.append(Phrase(language, sentence))
            continue
        start, current = 0, None
        for match in re.finditer(r"[א-ת\ufb1d-\ufb4f]+|[A-Za-z]+", sentence):
            lang = "he" if ord(match[0][0]) >= 0x05d0 else "en"
            if current and lang != current:
                pieces.append(Phrase(current, sentence[start:match.start()].strip()))
                start = match.start()
            current = lang
        pieces.append(Phrase(current or (pieces[-1].language if pieces else "en"), sentence[start:].strip()))
    if not pieces or any(len(p.text) > 600 for p in pieces):
        raise SpeechError("invalid_text")
    return pieces


def parse_voices(listing: str):
    voices = {"en": [], "he": []}
    for line in listing.splitlines():
        match = re.match(r"^\s*(.+?)\s+(en|he)[_-][A-Za-z]{2}\s+(?:#|$)", line)
        if match:
            voices[match[2]].append(match[1].strip())
    for lang, preferred in [("en", "Samantha"), ("he", "Carmit")]:
        voices[lang].sort(key=lambda voice: (voice != preferred, len(voice)))
    return voices


def _voices():
    if sys.platform != "darwin":
        return parse_voices("")
    try:
        result = subprocess.run([SAY, "-v", "?"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=5)
        return parse_voices(result.stdout)
    except (OSError, subprocess.SubprocessError):
        return parse_voices("")


def _stop(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if proc.poll() is not None:
            break
        try:
            os.killpg(proc.pid, sig)
            proc.wait(timeout=.3)
        except (OSError, subprocess.TimeoutExpired):
            continue
    for stream in (proc.stdin, proc.stdout):
        if stream:
            stream.close()


def _drain(proc, stopped, timeout: float, payload: bytes | None = None, code="playback_failed"):
    deadline = time.monotonic() + timeout
    try:
        while True:
            if stopped():
                raise SpeechError("cancelled")
            if time.monotonic() >= deadline:
                raise SpeechError("worker_timeout")
            try:
                proc.communicate(input=payload, timeout=POLL)
                if proc.returncode:
                    raise SpeechError(code)
                return
            except subprocess.TimeoutExpired:
                payload = None
    finally:
        _stop(proc)


class Engines:
    """Single queue consumer. Synthesis and playback overlap, with no parallel model calls."""
    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir).expanduser().absolute()
        self._voices = _voices()
        self._closed = threading.Event()
        self._serial = threading.Lock()
        # Status can be polled concurrently with synthesis. Keep the child
        # reference and its identity together until the OS confirms exit.
        self._lifecycle = threading.Lock()
        self._retiring = False
        self._worker = None
        self._loaded = None
        self._active = None

    def _command(self, engine):
        env_path = os.getenv("PARASHOOT_" + engine.upper() + "_WORKER")
        if env_path:
            path = Path(env_path)
            if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
                return None
            cmd = [str(path)]
        else:
            if getattr(sys, "frozen", False):
                return None
            venv = self.state_dir / "runtimes" / engine / "bin" / "python"
            worker = Path(__file__).with_name("worker.py")
            if not worker.is_file() or not venv.is_file() or not os.access(venv, os.X_OK):
                return None
            cmd = [str(venv), "-I", str(worker)]
        return cmd + [engine, str(self.state_dir / "models" / engine)]

    def status(self):
        hebrew = bool(self._voices["he"])
        player = os.access(PLAYER, os.X_OK)
        output = {}
        with self._lifecycle:
            proc = self._worker
            pid = proc.pid if proc is not None and proc.poll() is None else None
            owner, loaded, retiring = self._active, self._loaded, self._retiring
        for engine in ENGINES:
            reason = None
            if self._closed.is_set():
                reason = "service_closed"
            elif not player:
                reason = "engine_unavailable"
            elif engine == "native":
                if not os.access(SAY, os.X_OK) or not self._voices["en"]:
                    reason = "english_voice_missing"
            elif not self._command(engine):
                reason = "runtime_missing"
            elif not model_assets.present(engine, self.state_dir):
                reason = "model_missing"
            worker_pid = pid if owner == engine else None
            warm = engine == "native" or (worker_pid is not None and loaded == engine and not retiring)
            output[engine] = {"available": reason is None, "warm": reason is None and warm,
                              "worker_pid": worker_pid, "unloading": worker_pid is not None and retiring,
                              "hebrew": hebrew, "reason": reason}
        return output

    def _reset(self):
        with self._lifecycle:
            worker = self._worker
            if worker is None:
                return True
            self._retiring = True
            self._loaded = None
        _stop(worker)
        with self._lifecycle:
            if worker.poll() is None:
                # Never start a second model while the previous process lives.
                return False
            self._worker = self._active = None
            self._retiring = False
            return True

    def release_inactive(self, selected: str | None) -> bool:
        """Called by the queue worker between jobs, never from a synthesis callback."""
        with self._serial:
            if self._worker is None:
                return True
            if self._active == selected and not self._retiring and self._worker.poll() is None:
                return True
            return self._reset()

    def _neural(self, engine, text, path, voice, rate, stopped):
        if stopped():
            raise SpeechError("cancelled")
        if (self._active != engine or self._worker is None or self._retiring
                or self._worker.poll() is not None):
            if not self._reset():
                raise SpeechError("worker_failed")
            if stopped():
                raise SpeechError("cancelled")
            command = self._command(engine)
            if not command:
                raise SpeechError("runtime_missing")
            child = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0,
                env=dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                         HF_HUB_DISABLE_TELEMETRY="1", PYINSTALLER_RESET_ENVIRONMENT="1"),
            )
            with self._lifecycle:
                self._worker, self._active = child, engine
        worker = self._worker
        req = {"text": text, "voice": voice, "rate": rate, "file": str(path) if path else None}
        try:
            worker.stdin.write((json.dumps(req) + "\n").encode())
            deadline = time.monotonic() + 120
            output = bytearray()
            while not output.endswith(b"\n"):
                if stopped():
                    raise SpeechError("cancelled")
                if time.monotonic() > deadline:
                    raise SpeechError("worker_timeout")
                if select.select([worker.stdout], [], [], POLL)[0]:
                    chunk = os.read(worker.stdout.fileno(), 128)
                    if not chunk or len(output) > 128:
                        raise SpeechError("worker_failed")
                    output.extend(chunk)
            if bytes(output) != b"ok\n":
                raise SpeechError("synthesis_failed")
            with self._lifecycle:
                self._loaded = engine
        except Exception as error:
            self._reset()
            if isinstance(error, SpeechError):
                raise
            raise SpeechError("worker_failed") from None

    def _voice(self, engine, lang, voice):
        if lang == "he" or engine == "native":
            names = self._voices[lang]
            if not names:
                raise SpeechError("hebrew_voice_missing" if lang == "he" else "english_voice_missing")
            if voice and engine == "native":
                if voice in names:
                    return voice
                if voice not in self._voices["en"] + self._voices["he"]:
                    raise SpeechError("invalid_voice")
            return names[0]
        if voice is not None and (not isinstance(voice, str) or not re.fullmatch(r"[A-Za-z][A-Za-z_0-9]{0,39}", voice)):
            raise SpeechError("invalid_voice")
        return voice

    def _generate(self, engine, phrase, path, voice, rate, stopped):
        if engine == "native" or phrase.language == "he":
            proc = subprocess.Popen(
                [SAY, "-v", voice, "-r", str(round(185 * rate)), "-o", str(path), "-f", "-"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            _drain(proc, stopped, 45, phrase.text.encode("utf-8"), "synthesis_failed")
        else:
            self._neural(engine, phrase.text, path, voice, rate, stopped)
        if not path.is_file() or path.stat().st_size < 44:
            raise SpeechError("synthesis_failed")

    def _play(self, path, speed, stopped, started):
        options = ["-r", str(speed)] if speed != 1 else []
        try:
            proc = subprocess.Popen(
                [PLAYER, *options, str(path)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except OSError:
            raise SpeechError("playback_failed") from None
        try:
            started()
        except Exception:
            _stop(proc)
            raise
        _drain(proc, stopped, 180)

    def _check(self, engine, cancel):
        if self._closed.is_set():
            raise SpeechError("service_closed")
        if cancel.is_set():
            raise SpeechError("cancelled")
        if engine not in ENGINES:
            raise SpeechError("unknown_engine")
        reason = self.status()[engine]["reason"]
        if reason:
            raise SpeechError(reason)

    def warm(self, engine: str, cancel: threading.Event):
        with self._serial:
            self._check(engine, cancel)
            if engine != "native" and not self.status()[engine]["warm"]:
                self._neural(engine, "Ready.", None, None, 1.0,
                             lambda: cancel.is_set() or self._closed.is_set())

    def speak(self, text: str, engine: str, cancel: threading.Event, on_event: Callable[[str], None],
              *, voice: str | None = None, rate: float = 1.0, language: str = "auto"):
        if isinstance(rate, bool) or not isinstance(rate, (float, int)) or not math.isfinite(rate) or not .7 <= rate <= 1.5:
            raise SpeechError("invalid_rate")
        with self._serial:
            self._check(engine, cancel)
            parts = split_text(text, language)
            # Check all language requirements before beginning any audio.
            work = [(part, self._voice(engine, part.language, voice)) for part in parts]
            with tempfile.TemporaryDirectory(prefix="parashoot-") as tmp:
                self._pipeline(engine, work, rate, cancel, on_event, Path(tmp))

    def _pipeline(self, engine, work, rate, cancel, emit, tmp):
        halt = threading.Event()
        buffer = Queue(maxsize=1)
        complete = threading.Event()
        errors = []

        def stopped():
            return cancel.is_set() or halt.is_set() or self._closed.is_set()

        def synthesize():
            try:
                for index, (phrase, voice) in enumerate(work):
                    if stopped():
                        break
                    native = engine == "native" or phrase.language == "he"
                    path = tmp / f"{index}.{'aiff' if native else 'wav'}"
                    self._generate(engine, phrase, path, voice, rate, stopped)
                    if not index and not stopped():
                        emit("audio_ready")
                    # Block when the consumer already has an utterance ready.
                    while not stopped():
                        try:
                            buffer.put((path, rate if engine == "qwen" and not native else 1.0), timeout=POLL)
                            break
                        except Full:
                            pass
            except Exception as error:
                errors.append(error if isinstance(error, SpeechError) else SpeechError("synthesis_failed"))
            finally:
                complete.set()

        thread = threading.Thread(target=synthesize, name="ParaShoot-synthesis", daemon=True)
        thread.start()
        first = True
        try:
            while not stopped():
                try:
                    path, speed = buffer.get(timeout=POLL)
                except Empty:
                    if complete.is_set() and buffer.empty():
                        break
                    continue
                if stopped():
                    break
                self._play(path, speed, stopped, lambda: emit("playback_started") if first else None)
                first = False
                path.unlink(missing_ok=True)
        finally:
            halt.set()
            thread.join()
        if cancel.is_set() or self._closed.is_set():
            raise SpeechError("cancelled")
        if errors:
            raise errors[0]

    def close(self):
        self._closed.set()
        with self._serial:
            self._reset()
