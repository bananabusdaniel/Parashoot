"""Collect an inventory and local notices for third-party packaging review."""
import importlib.metadata as md
import sys
from pathlib import Path

with Path(sys.argv[1]).open("w", encoding="utf-8") as f:
    f.write("Build environment inventory. Includes build-only dependencies.\n")
    f.write((Path(sys.base_prefix) / "lib/python3.12/LICENSE.txt").read_text(errors="replace")
            if (Path(sys.base_prefix) / "lib/python3.12/LICENSE.txt").exists() else
            "Python license: https://docs.python.org/3/license.html\n")
    for dist in sorted(md.distributions(), key=lambda d: d.metadata.get("Name", "").lower()):
        print("\n---", dist.metadata.get("Name", ""), dist.version, file=f)
        print(dist.metadata.get("License-Expression") or dist.metadata.get("License", ""), file=f)
        for item in dist.files or ():
            if not item.name.lower().startswith(("license", "copying", "notice")):
                continue
            path = dist.locate_file(item)
            if path.is_file() and path.stat().st_size <= 500_000:
                f.write(path.read_text(encoding="utf-8", errors="replace"))
                f.write("\n")
