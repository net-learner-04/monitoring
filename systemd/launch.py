"""Start a service with the base interpreter and only this checkout's dependencies."""
import runpy
import site
import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    venv = root / ".venv"
    # The unit uses -I -S, so user and system site packages are excluded.
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    paths = [Path(path) for path in site.getsitepackages([str(venv)])]
    # Some Linux distributions split native extensions and pure Python packages.
    paths.extend(venv / lib / version / "site-packages" for lib in ("lib", "lib64"))
    for directory in dict.fromkeys(path.resolve() for path in paths):
        if directory.is_dir():
            site.addsitedir(str(directory))
    sys.path.insert(0, str(root))

    module = sys.argv.pop(1)
    if module not in ("main", "gunicorn"):
        raise SystemExit("Expected main or gunicorn")
    runpy.run_module(module, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
