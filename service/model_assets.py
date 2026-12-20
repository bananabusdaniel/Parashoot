"""Explicit, HTTPS-only ParaShoot weight installation. Speech requests never call this."""
from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import ssl
import tempfile
from typing import Callable
from urllib import request, parse

KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/"
QWEN_REVISION = "049ef77fe8816b536193c0c25f9a214d17921282"
QWEN = f"https://huggingface.co/mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-8bit/resolve/{QWEN_REVISION}/"
BASE = {"kokoro": KOKORO, "qwen": QWEN}
REQUIRED = {
    "kokoro": ("kokoro-v1.0.onnx", "voices-v1.0.bin"),
    "qwen": ("config.json", "generation_config.json", "merges.txt", "model.safetensors",
             "model.safetensors.index.json", "preprocessor_config.json", "tokenizer_config.json",
             "vocab.json", "speech_tokenizer/config.json", "speech_tokenizer/configuration.json",
             "speech_tokenizer/model.safetensors", "speech_tokenizer/preprocessor_config.json"),
}
# Public digests from GitHub release model-files-v1.1 and the pinned Hugging Face files.
SHA256 = {"kokoro-v1.0.onnx": "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a",
          "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
          "model.safetensors": "3bcb2c4a127e6243e81a30b7126c7865f686d3559de4f938e5d3b150c6a9560d",
          "speech_tokenizer/model.safetensors": "836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258"}
EST_BYTES = {"kokoro": 354_000_000, "qwen": 1_985_000_000}
MIN_BYTES = {"kokoro-v1.0.onnx": 300_000_000, "voices-v1.0.bin": 20_000_000,
             "model.safetensors": 1_200_000_000, "speech_tokenizer/model.safetensors": 600_000_000}
DEFAULT_STATE = Path.home() / "Library" / "Application Support" / "ParaShoot"


class AssetError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def present(engine: str, state_dir: Path) -> bool:
    if engine not in REQUIRED:
        return False
    root = Path(state_dir) / "models" / engine
    try:
        return (not root.is_symlink() and all(
            (root / item).is_file() and not (root / item).is_symlink()
            and (root / item).stat().st_size >= MIN_BYTES.get(item, 1)
            for item in REQUIRED[engine]
        ))
    except OSError:
        return False


class SecureRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = parse.urlparse(newurl)
        if url.scheme.lower() != "https" or not url.hostname or url.username or url.password:
            raise AssetError("insecure_redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    return request.build_opener(SecureRedirect(), request.HTTPSHandler(context=ctx))


def _install(engine: str, state_dir: Path, progress: Callable[[int, int], None] | None):
    if engine not in REQUIRED:
        raise AssetError("unknown_engine")
    store = Path(state_dir) / "models"
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    if store.is_symlink() or store.stat().st_uid != os.getuid():
        raise AssetError("invalid_model_directory")
    dest = store / engine
    total = EST_BYTES[engine]
    lock = os.open(store / f".{engine}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AssetError("install_in_progress") from None
        if dest.exists() or dest.is_symlink():
            if present(engine, state_dir):
                if progress:
                    progress(total, total)
                return
            raise AssetError("incomplete_model_directory")
        if shutil.disk_usage(store).free < total + 100_000_000:
            raise AssetError("insufficient_space")
        op = _opener()
        done = 0
        if progress:
            progress(0, total)
        with tempfile.TemporaryDirectory(dir=store, prefix=f".stage-{engine}-") as tmp:
            staging = Path(tmp) / engine
            hashes = {}
            for item in REQUIRED[engine]:
                target = staging / item
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                digest = hashlib.sha256()
                count = 0
                with op.open(BASE[engine] + item, timeout=60) as response, target.open("xb") as out:
                    expected = response.headers.get("Content-Length")
                    while data := response.read(1024 * 1024):
                        count += len(data)
                        done += len(data)
                        if done > int(total * 1.15) or (item not in MIN_BYTES and count > 16_000_000):
                            raise AssetError("invalid_asset_size")
                        out.write(data)
                        digest.update(data)
                        if progress:
                            progress(min(done, total - 1), total)
                if count < MIN_BYTES.get(item, 1) or (expected and int(expected) != count):
                    raise AssetError("incomplete_asset")
                if item.endswith(".json"):
                    json.loads(target.read_bytes())
                hashes[item] = digest.hexdigest()
                if item in SHA256 and hashes[item] != SHA256[item]:
                    raise AssetError("asset_digest_mismatch")
            (staging / ".receipt.json").write_text(json.dumps({"source": BASE[engine], "sha256": hashes}, indent=2))
            if dest.exists() or dest.is_symlink():
                raise AssetError("model_directory_exists")
            staging.rename(dest)
            if progress:
                progress(total, total)
    finally:
        os.close(lock)


def install_model(engine: str, state_dir: Path, *, progress: Callable[[int, int], None] | None = None) -> None:
    """Install explicitly requested static model data from a fixed source. No remote code."""
    try:
        _install(engine, state_dir, progress)
    except AssetError:
        raise
    except (OSError, ValueError, EOFError) as exc:
        raise AssetError("model_download_failed") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=tuple(REQUIRED))
    parser.add_argument("--state-dir", type=Path, default=Path(os.getenv("PARASHOOT_STATE_DIR", DEFAULT_STATE)))
    args = parser.parse_args()
    os.umask(0o077)
    last = -1

    def show(done, total):
        nonlocal last
        now = 100 * done // total
        if now != last:
            print(f"\r{args.engine}: {now:3}%", flush=True, end="")
            last = now

    try:
        install_model(args.engine, args.state_dir.expanduser(), progress=show)
    except AssetError as error:
        parser.exit(1, f"\nAsset installation failed ({error.code}).\n")
    print()


if __name__ == "__main__":
    main()
