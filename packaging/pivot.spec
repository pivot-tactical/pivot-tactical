# PyInstaller spec for PIVOT (spec §9.1, §13.4).
#
# Cross-platform: the same spec builds the Windows (.exe) and Linux bundles; the
# release workflow runs it on each OS and packages dist/PIVOT-Tactical/ as a
# win64 .zip or a linux-x86_64 .tar.gz.
#
# Built in --onedir mode so the one LGPL component, libsndfile (LGPL-2.1, via
# soundfile), stays a separate, replaceable shared library — satisfying the LGPL
# relink obligation (§13.4, see REBUILD-LGPL.md). The server is headless, so no
# Qt/PySide6 is bundled. Explicit hidden imports cover faster-whisper and
# CTranslate2 native deps (§9.1, §10 risk register). PyAV is NOT bundled: its
# wheels ship FFmpeg linked against GPL libx264/libx265, so the build action
# uninstalls it and packaging/stubs/av stands in for faster-whisper's unused
# `import av` (see the stub's docstring). The
# built React frontend (frontend/dist) and the legal files are bundled as data
# (at the bundle root, found via sys._MEIPASS) so all attribution travels with
# the binary (§13.8).
#
#   Build:  pyinstaller packaging/pivot.spec
#   Output: dist/PIVOT-Tactical/PIVOT-Tactical(.exe)

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules, copy_metadata

REPO = Path(os.getcwd())
SERVER = REPO / "server"
FRONTEND_DIST = REPO / "frontend" / "dist"

hidden = []
for pkg in ("faster_whisper", "ctranslate2", "scipy.signal"):
    hidden += collect_submodules(pkg)

# The CI-generated build info (prerelease version / git SHA / date) is imported
# lazily, so PyInstaller's analysis misses it. Add it explicitly when present so
# the packaged app reports its real version instead of the base __version__
# (which breaks the prerelease update channel — every -dev.N would sort below it).
if (SERVER / "pivot" / "_buildinfo.py").exists():
    hidden.append("pivot._buildinfo")

binaries = []
for pkg in ("ctranslate2",):
    binaries += collect_dynamic_libs(pkg)

datas = [
    # Attribution / LGPL notices ship alongside the binary (§13.8).
    (str(REPO / "LICENSE"), "."),
    (str(REPO / "NOTICE"), "."),
    (str(REPO / "THIRD-PARTY-LICENSES.md"), "."),
    (str(REPO / "REBUILD-LGPL.md"), "."),
    # Full licence texts that no package ships for us (LGPL-2.1 for libsndfile,
    # Apache-2.0 for tokenizers).
    (str(REPO / "licenses"), "licenses"),
]

# Each runtime package's dist-info folder carries its own LICENSE file(s), so
# copying the metadata ships every component's full licence text.
RUNTIME_DISTS = (
    "ctranslate2", "cryptography", "fastapi", "faster-whisper",
    "numpy", "pydantic", "pydantic-settings", "python-multipart", "scipy",
    "soundfile", "sqlalchemy", "starlette", "uvicorn", "websockets",
)
for dist in RUNTIME_DISTS:
    datas += copy_metadata(dist)

# Indirect runtime packages (pulled in by faster-whisper and the web stack) also
# end up in the bundle, so ship their dist-info licence files too. Which ones
# are installed differs a little by platform (uvloop is Linux-only, for one),
# so a missing one is skipped with a warning instead of failing the build.
TRANSITIVE_DISTS = (
    "annotated-doc", "annotated-types", "anyio", "cffi", "click", "filelock",
    "fsspec", "h11", "hf-xet", "httpcore2", "httptools", "httpx2",
    "huggingface-hub", "idna", "onnxruntime", "opentelemetry-api", "packaging",
    "pycparser", "pydantic-core", "python-dotenv", "PyYAML", "tokenizers", "tqdm",
    "truststore", "typing-extensions", "typing-inspection", "uvloop", "watchfiles",
    "colorama",
)
for dist in TRANSITIVE_DISTS:
    try:
        datas += copy_metadata(dist)
    except Exception as exc:  # not installed on this platform
        print(f"pivot.spec: no metadata for {dist} ({exc}); skipping")

# onnxruntime keeps its LICENSE and third-party notices in the package folder,
# not in its dist-info, and PyInstaller's hook doesn't collect them.
import importlib.util as _ilu  # noqa: E402

_ort = _ilu.find_spec("onnxruntime")
if _ort is not None and _ort.submodule_search_locations:
    _ort_dir = Path(next(iter(_ort.submodule_search_locations)))
    for _name in ("LICENSE", "ThirdPartyNotices.txt"):
        if (_ort_dir / _name).is_file():
            datas.append((str(_ort_dir / _name), "licenses/onnxruntime"))

# React's MIT licence, from the frontend install used for the build.
for pkg in ("react", "react-dom"):
    lic = REPO / "frontend" / "node_modules" / pkg / "LICENSE"
    if lic.is_file():
        datas.append((str(lic), f"licenses/{pkg}"))
if FRONTEND_DIST.is_dir():
    # Served by FastAPI at the LAN address; located via PIVOT_FRONTEND_DIST or
    # the bundled 'frontend_dist' folder (see pivot.api.app.frontend_dist_dir).
    datas.append((str(FRONTEND_DIST), "frontend_dist"))


a = Analysis(
    [str(SERVER / "pivot" / "__main__.py")],
    pathex=[str(REPO / "packaging" / "stubs"), str(SERVER)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest"],
    noarchive=False,
)

# Licence guard: fail the build if FFmpeg or a GPL codec slipped back in (e.g.
# PyAV reinstalled, or the stub dropped from pathex).
_FORBIDDEN = ("avcodec", "avformat", "avutil", "x264", "x265")
_bundled = [dest for dest, *_ in list(a.binaries) + list(a.datas)]
_bad = [d for d in _bundled if any(f in Path(d).name.lower() for f in _FORBIDDEN)]
if _bad:
    raise SystemExit(f"FFmpeg/GPL codec libraries in the bundle: {_bad}")

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PIVOT-Tactical",
    console=True,  # headless server: log to the console; the UI is in the browser
    icon=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="PIVOT-Tactical",  # dist/PIVOT-Tactical/ — onedir keeps libsndfile swappable (§13.4)
)
