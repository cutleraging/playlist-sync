"""Merge binary Python wheels for a runtime shared by Apple Silicon and Intel."""
import argparse
import importlib.metadata
import subprocess
import sys
import tempfile
from pathlib import Path
import zipfile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site_packages", type=Path)
    args = parser.parse_args()
    site = args.site_packages.resolve()
    for distribution in importlib.metadata.distributions(path=[str(site)]):
        binaries = [Path(str(path)) for path in distribution.files or []
                    if str(path).endswith((".so", ".dylib")) and (site / path).is_file()]
        pending = []
        for path in binaries:
            architectures = subprocess.check_output(["lipo", "-archs", str(site / path)], text=True).split()
            if not {"arm64", "x86_64"}.issubset(architectures):
                pending.append((path, architectures))
        if not pending:
            continue
        name, version = distribution.metadata["Name"], distribution.version
        with tempfile.TemporaryDirectory(prefix="playlist-python-wheels-") as directory:
            root = Path(directory)
            for architecture in ("arm64", "x86_64"):
                needed = [path for path, architectures in pending if architecture not in architectures]
                if not needed:
                    continue
                wheels = root / architecture
                wheels.mkdir()
                command = [sys.executable, "-m", "pip", "download", "--disable-pip-version-check", "--no-deps",
                           "--only-binary=:all:", "--dest", str(wheels)]
                for macos in ("15_0", "14_0", "13_0", "12_0", "11_0", "10_15", "10_14", "10_13", "10_9"):
                    command += ["--platform", f"macosx_{macos}_{architecture}"]
                command += ["--platform", "macosx_11_0_universal2", f"{name}=={version}"]
                subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
                with zipfile.ZipFile(next(wheels.glob("*.whl"))) as wheel:
                    for index, path in enumerate(needed):
                        other = root / f"other-{architecture}-{index}"
                        other.write_bytes(wheel.read(path.as_posix()))
                        destination = site / path
                        merged = root / f"merged-{architecture}-{index}"
                        subprocess.run(["lipo", "-create", str(destination), str(other), "-output", str(merged)], check=True)
                        destination.write_bytes(merged.read_bytes())
                print(f"Merged {name} {version}: {architecture}")
    for path in site.rglob("*"):
        if path.is_file() and not path.name.startswith("._") and path.suffix in {".so", ".dylib"}:
            architectures = subprocess.check_output(["lipo", "-archs", str(path)], text=True).split()
            if not {"arm64", "x86_64"}.issubset(architectures):
                raise RuntimeError(f"Python runtime has an incomplete architecture: {path.name}")
            subprocess.run(["codesign", "--force", "--sign", "-", str(path)], check=True, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
