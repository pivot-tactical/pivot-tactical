"""Stand-in for PyAV in the packaged build.

faster-whisper does ``import av`` at import time, but only calls into it from
``decode_audio`` (reading audio *files*). PIVOT always hands it a 16 kHz numpy
array, so that path never runs. The real PyAV wheels bundle FFmpeg linked
against GPL-2.0+ libx264/libx265, which the distributed app must not ship (see
THIRD-PARTY-LICENSES.md), so the release build uninstalls PyAV and puts this
module on PyInstaller's path in its place.

Any attribute access fails loudly, so if a future faster-whisper starts using
PyAV on the numpy path the packaged app raises a clear error rather than
silently misbehaving. Development installs use the real PyAV.
"""

STUB = True


def __getattr__(name):
    raise ImportError(
        f"av.{name} is unavailable: the packaged PIVOT build replaces PyAV with a "
        "stub (packaging/stubs/av). Pass audio to faster-whisper as a numpy array."
    )
