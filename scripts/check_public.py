"""Check the complete Git index before publishing. Also review git diff --cached."""
import re
import subprocess
from pathlib import Path

# Report locations only, never matching values. This is a heuristic check.
SENSITIVE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|\b(?:gh[pousr]_|github_pat_|sk-|hf_|xox[baprs]-)[\w-]{16,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|(?i:bearer\s+[\w./+=-]{16,}|https?://[^/\s]+:[^/\s]+@)"
    r"|(?i:\b\w*(?:password|passwd|token|secret|api_?key)\b[\"']?\s*[:=]\s*[\"']?[\w+/.=-]{10,}(?=[\"'\s,;}\]]|$))"
    r"|^\s*[a-fA-F0-9]{64}\s*$"
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=Path(__file__).resolve().parents[1])


def check():
    ignored = set(git("ls-files", "-ci", "-z", "--exclude-per-directory=.gitignore").split(b"\0"))
    entries = git("ls-files", "--stage", "-z").split(b"\0")[:-1]
    if not entries:
        yield "The index is empty. Stage the audited source files first."
    for entry in entries:
        meta, name = entry.split(b"\t", 1)
        mode, oid, stage = meta.split()
        path = name.decode("utf-8", errors="replace")
        if name in ignored or mode not in (b"100644", b"100755") or stage != b"0":
            yield f"{path!r} is ignored, unresolved or not a regular source file"
            continue
        if int(git("cat-file", "-s", oid)) > 1_000_000:
            yield f"{path!r} exceeds the source size limit"
            continue
        try:
            source = git("cat-file", "blob", oid).decode("utf-8")
        except UnicodeDecodeError:
            yield f"{path!r} is not UTF-8 source"
            continue
        if "\0" in source:
            yield f"{path!r} contains binary data"
            continue
        for number, line in enumerate(source.splitlines(), 1):
            if path == ".env.example" and line.strip() and not line.startswith("#"):
                if not re.fullmatch(r"PARASHOOT_(PYTHON|SIGN_IDENTITY|NOTARY_PROFILE)=", line):
                    yield f"{path}:{number} expected an empty placeholder"
            if SENSITIVE.search(line):
                yield f"{path!r}:{number} possible credential"


if __name__ == "__main__":
    findings = list(check())
    if findings:
        raise SystemExit("\n".join(findings))
    print("The staged source passed the publication checks.")
