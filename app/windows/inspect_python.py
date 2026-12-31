"""Print build-relevant interpreter/package metadata without importing packages."""

from __future__ import annotations

import importlib.metadata
import json
import sys
import sysconfig


PACKAGES = ("pyinstaller", "pywebview", "pythonnet", "clr-loader", "yt-dlp", "yt-dlp-ejs",
            "mutagen", "certifi", "requests", "urllib3", "websockets")


def report() -> dict:
    versions = {}
    for name in PACKAGES:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return dict(version=sys.version.split()[0], implementation=sys.implementation.name,
                platform=sysconfig.get_platform(), freeThreaded=bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
                executable=sys.executable, packages=versions)


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
