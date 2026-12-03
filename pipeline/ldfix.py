"""Make numpy importable when the Flox environment is not active.

The venv's Python is a Nix build linked against glibc 2.44 in `/nix/store`, but
numpy's C extension needs libraries that the loader only finds once Flox has set
`LD_LIBRARY_PATH`. Outside `flox activate` you get:

    ImportError: libstdc++.so.6: cannot open shared object file

The libraries are present in the Nix store; they are just not on the loader path.

This module resolves them and preloads them with ``ctypes.CDLL(..., RTLD_GLOBAL)``
**in-process**. Preloading is the right tool here, and re-exec'ing was the wrong
one: re-exec replaces the process, which loses pytest's reporting and silently
drops output. Preloading only extends the symbol table.

Two libraries matter, in order:

1. ``libstdc++.so.6`` from the *interpreter's own toolchain* — the directory
   holding the ``libgcc_s`` it already loaded. Using the system libstdc++ fails:
   ``ldd`` finds it, but it was built for an older glibc.
2. ``libz.so.1`` from a store zlib, which the Nix Python does not put on the path.

When Flox is active, or on a normal system Python, ``_probe()`` succeeds and this
module does nothing at all.
"""

from __future__ import annotations

import ctypes
import glob
import os
import subprocess
import sys

_GUARD = "_PIPELINE_LD_PRELOADED"


def _probe() -> bool:
    """True when numpy already imports in this process's environment."""
    try:
        subprocess.run(
            [sys.executable, "-c", "import numpy"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=True,
        )
        return True
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return False


def _interpreter_gcc_dir() -> str | None:
    """The gcc runtime dir belonging to this interpreter's build.

    Anchored on the ``libgcc_s`` the interpreter already loaded, so the
    ``libstdc++`` found here is from the matching toolchain.
    """
    try:
        out = subprocess.run(
            ["ldd", sys.executable], capture_output=True, text=True, timeout=60
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in out.splitlines():
        if "libgcc_s.so" in line and "=>" in line:
            directory = os.path.dirname(line.split("=>", 1)[1].strip().split()[0])
            if os.path.exists(os.path.join(directory, "libstdc++.so.6")):
                return directory
    return None


def _store_lib(soname: str) -> str | None:
    """First Nix-store match for ``soname`` (e.g. ``libz.so.1``)."""
    for pattern in (f"/nix/store/*/lib/{soname}", f"/nix/store/*/lib/{soname}.*"):
        matches = sorted(glob.glob(pattern))
        if matches:
            return matches[0]
    return None


def _preload(path: str, label: str) -> bool:
    try:
        # RTLD_GLOBAL puts the symbols in the global namespace, which is what the
        # extension modules resolve against.
        ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
        return True
    except OSError:
        sys.stderr.write(f"[env] could not preload {label} from {path}\n")
        return False


def ensure_libstdcxx() -> None:
    """Preload the libraries numpy needs, if they are not already resolvable."""
    if os.environ.get(_GUARD):
        return
    if _probe():
        return

    gcc_dir = _interpreter_gcc_dir()
    preloaded = False
    if gcc_dir:
        preloaded |= _preload(os.path.join(gcc_dir, "libstdc++.so.6"), "libstdc++")

    libz = _store_lib("libz.so.1")
    if libz:
        preloaded |= _preload(libz, "libz")

    if preloaded:
        os.environ[_GUARD] = "1"
