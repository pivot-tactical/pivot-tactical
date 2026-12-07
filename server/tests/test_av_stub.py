"""The packaged build swaps PyAV for packaging/stubs/av (GPL codecs, see
THIRD-PARTY-LICENSES.md). These tests keep that stub importable and make sure
faster-whisper still imports and accepts numpy audio with it in place."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

STUBS = Path(__file__).resolve().parents[2] / "packaging" / "stubs"


def _run(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 (fixed interpreter, test-owned code)
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(STUBS)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_stub_imports_and_fails_loudly_on_use():
    r = _run(
        "import av\n"
        "assert av.STUB\n"
        "try:\n"
        "    av.open\n"
        "except ImportError as e:\n"
        "    print('ok', e)\n"
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("ok")


@pytest.mark.skipif(
    importlib.util.find_spec("faster_whisper") is None,
    reason="transcription extra not installed",
)
def test_faster_whisper_imports_with_stub():
    # Only `import faster_whisper` touches av; the numpy path never calls it.
    r = _run(
        "import av, faster_whisper\n"
        "assert av.STUB\n"
        "from faster_whisper.audio import pad_or_trim\n"
        "import numpy as np\n"
        "print(pad_or_trim(np.zeros(10, dtype=np.float32), 20).shape)\n"
    )
    assert r.returncode == 0, r.stderr
    assert "(20,)" in r.stdout
