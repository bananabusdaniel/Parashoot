"""Launch the packaged, isolated server. This never requests playback."""
import http.client
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time


def main(app: Path, flavor: str):
    assert flavor in ("standard", "full")
    assert (app / "Contents/Resources/Skydive.md").stat().st_size > 100
    assert (app / "Contents/Resources/SKILL.md").stat().st_size > 100
    def bundled(name):
        return app / "Contents/Helpers" / (name + ".app") / "Contents/MacOS" / name
    for name in ["ParaShootKokoro", "ParaShootQwen"]:
        assert bundled(name).is_file() == (flavor == "full")
        if flavor == "full":
            subprocess.run([str(bundled(name)), "--check-runtime", name.removeprefix("ParaShoot").lower()],
                           timeout=120, check=True, stdin=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory(prefix="parashoot-test-") as folder:
        state = Path(folder)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        command = [str(bundled("ParaShootService")), "--port", str(port), "--state-dir", folder]
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 45
            expected_line = f"ParaShoot ready at http://127.0.0.1:{port} (authentication required)".encode()
            output = bytearray()
            while b"\n" not in output:
                if time.monotonic() > deadline or len(output) > 4096:
                    raise RuntimeError("Service readiness line timed out")
                if select.select([proc.stdout], [], [], .25)[0]:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        raise RuntimeError("Service closed the readiness pipe")
                    output.extend(chunk)
            if output.splitlines()[0] != expected_line:
                raise RuntimeError("Service readiness message changed")

            for path in ("/health", "/status"):
                while True:
                    if proc.poll() is not None:
                        raise RuntimeError(f"Service exited with status {proc.returncode}")
                    try:
                        token = (state / "service-token").read_text().strip()
                        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                        connection.request("GET", path, headers={"Authorization": "Bearer " + token})
                        response = connection.getresponse()
                        data = json.loads(response.read())
                        connection.close()
                        assert response.status == 200 and data["ok"]
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise RuntimeError("Bundled service did not become ready") from None
                        time.sleep(.2)
            assert data["default_backend"] == "native"
            assert {"native", "kokoro", "qwen"} <= set(data["backends"])
            assert data["active"] is None
            if os.access("/usr/bin/afplay", os.X_OK):
                expected = "model_missing" if flavor == "full" else "runtime_missing"
                for engine in ("kokoro", "qwen"):
                    assert data["backends"][engine]["reason"] == expected, data["backends"][engine]
            # Verify a real command against a temporary queue. A muted session
            # must not start a player, even on a Mac with no system voices.
            client = [str(bundled("ParaShootService")), "ctl", "--state-dir", folder,
                      "--port", str(port)]
            def query(*args):
                result = subprocess.run([*client, *args], timeout=25, check=True,
                                        capture_output=True, stdin=subprocess.DEVNULL)
                return json.loads(result.stdout)
            assert query("session", "off")["enabled"] is False
            assert query("status")["enabled"] is False
            if data["backends"]["native"]["available"]:
                reset = query("session", "on")
                assert reset["enabled"] and reset["default_backend"] == "native"
                assert reset["language"] == "auto" and reset["rate"] == 1.0
            subprocess.run([str(bundled("ParaShootService")), "diagnostics", "export", "--help"],
                           timeout=25, check=True, stdout=subprocess.DEVNULL)
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    print("Packaged service and diagnostics started successfully.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2])
