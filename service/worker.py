"""Private, local, single-engine ParaShoot subprocess. stdin/stdout are framed JSON."""
from __future__ import annotations
import io
import json
import multiprocessing
import os
from pathlib import Path
import sys
import wave

# Physical models and environments are installed only on explicit request.
for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "DO_NOT_TRACK"):
    os.environ[key] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"


def load(engine: str, root: Path):
    if engine == "kokoro":
        from kokoro_onnx import Kokoro
        return Kokoro(str(root / "kokoro-v1.0.onnx"), str(root / "voices-v1.0.bin"))
    if engine == "qwen":
        from mlx_audio.tts.utils import load_model
        return load_model(str(root.resolve()))
    raise ValueError("unknown engine")


def generate(engine, model, text, voice, rate):
    import numpy as np
    if engine == "kokoro":
        name = voice or "af_heart"
        lang = "en-gb" if name.startswith("b") else "en-us"
        audio, hz = model.create(text, voice=name, speed=rate, lang=lang)
        yield np.asarray(audio, dtype=np.float32).reshape(-1), int(hz)
    else:
        # Keep one inference at a time. The parent plays the previous phrase
        # while this process prepares the next. No reference audio or cloud API.
        for result in model.generate_custom_voice(
            text=text, speaker=voice or "Ryan", language="English", stream=False,
            max_tokens=768, verbose=False,
        ):
            yield np.asarray(result.audio, dtype=np.float32).reshape(-1), int(result.sample_rate)


def render(engine, model, req):
    import numpy as np
    target = req.get("file")
    hz = None
    frames = 0
    # Warm-up uses a fixed phrase and no disk output.
    buf = target if target else io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        for audio, sr in generate(engine, model, req["text"], req.get("voice"), req["rate"]):
            if hz is None:
                hz = sr
                wav.setframerate(hz)
            if sr != hz or hz <= 0 or not np.isfinite(audio).all():
                raise ValueError("bad audio")
            frames += len(audio)
            wav.writeframesraw((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        if not frames:
            raise ValueError("empty audio")


def main():
    if sys.argv[1:2] == ["--check-runtime"]:
        # Detect broken dynamic dependencies before packaging. No files or inference.
        if sys.argv[2:] == ["kokoro"]:
            from kokoro_onnx import Kokoro
            from onnxruntime import InferenceSession
            assert callable(Kokoro) and callable(InferenceSession)
        elif sys.argv[2:] == ["qwen"]:
            from mlx_audio.tts.utils import load_model
            from mlx_audio.tts.models.qwen3_tts import Model
            from transformers import AutoTokenizer
            if not all(callable(item) for item in (load_model, Model.generate_custom_voice,
                                                    AutoTokenizer.from_pretrained)):
                raise RuntimeError("Qwen model or tokenizer API is unavailable")
        else:
            raise SystemExit(2)
        return
    engine, folder = sys.argv[1:]
    # Native dependency progress messages must never mingle with the protocol.
    channel = os.fdopen(os.dup(1), "w", encoding="ascii", buffering=1)
    os.dup2(2, 1)
    model = load(engine, Path(folder))
    for line in os.fdopen(os.dup(0), "rb"):
        try:
            render(engine, model, json.loads(line))
            channel.write("ok\n")
        except Exception:
            channel.write("error\n")
        finally:
            del line


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
