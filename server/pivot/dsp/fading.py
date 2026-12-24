"""Frequency-interpolated fading model (spec §4.1.1).

Deep, slow fading at low HF easing to light flutter at VHF and essentially
nothing at UHF. ``fading_depth_db`` and ``fading_rate_hz`` come from the band
curve. Selective (frequency-dependent) fading is engaged only in the HF region
and is approximated by fading the low and high halves of the voice band with
decorrelated envelopes, producing a moving spectral tilt.

A fade lasts seconds and a live frame 20 ms, so the fading state is held from
one frame to the next: see :class:`Fading`.
"""

import math
from typing import TYPE_CHECKING

import numpy as np
from scipy import signal

from pivot.dsp.filters import cached_butter

if TYPE_CHECKING:
    from pivot.core.bands import BandConditions

_CROSSOVER_HZ = 1200.0
# The upper half of the band fades a little faster than the lower.
_HIGH_RATE_RATIO = 1.3
_MIN_RATE_HZ = 0.05
# Straight lines between unit-variance points have a mean variance of 2/3.
_INTERP_GAIN = math.sqrt(1.5)


class FadingEnvelope:
    """A smooth multiplicative gain that continues across calls.

    A band-limited Gaussian process in decibels: random control points
    ``rate_hz`` apart joined by straight lines, scaled so ~3σ spans the
    requested depth, and clamped so it dips rather than boosts.
    """

    def __init__(self, rng: np.random.Generator) -> None:
        self.rng = rng
        self._pos = float(rng.random())  # position between the two points
        self._points = rng.standard_normal(2)

    def step(self, n: int, sample_rate: int, depth_db: float, rate_hz: float) -> np.ndarray:
        """Gain for the next ``n`` samples."""
        per_sample = max(rate_hz, _MIN_RATE_HZ) / sample_rate
        end = self._pos + n * per_sample
        passed = int(end)
        points = np.concatenate((self._points, self.rng.standard_normal(passed)))
        g = np.interp(self._pos + per_sample * np.arange(n), np.arange(points.size), points)
        self._pos = end - passed
        self._points = points[-2:]
        gain_db = np.clip(g * (_INTERP_GAIN * depth_db / 3.0), -depth_db, 3.0)
        return 10.0 ** (gain_db / 20.0)


class Fading:
    """The fading on one net's signal path, continuous across frames.

    For non-selective (VHF/UHF) fading a single envelope multiplies the signal.
    For selective (HF) fading the band is split at 1.2 kHz and each half gets
    its own decorrelated envelope, so the spectral tilt wanders — the audible
    signature of HF selective fading.
    """

    def __init__(self, sample_rate: int, rng: np.random.Generator) -> None:
        self.sample_rate = sample_rate
        self._low = FadingEnvelope(rng)
        self._high = FadingEnvelope(rng)
        # Linkwitz-Riley crossover (a Butterworth pair in series): its halves
        # sum back to a flat response, so an unfaded voice is not coloured.
        wc = min(_CROSSOVER_HZ / (sample_rate / 2.0), 0.999)
        self._split = [
            np.tile(cached_butter(2, wc, btype=kind, output="sos"), (2, 1))
            for kind in ("low", "high")
        ]
        self._split_zi = [np.zeros((sos.shape[0], 2)) for sos in self._split]

    def apply(self, voice: np.ndarray, conditions: "BandConditions") -> np.ndarray:
        """Fade the next stretch of the received signal."""
        depth, rate = conditions.fading_depth_db, conditions.fading_rate_hz
        n, sr = voice.size, self.sample_rate
        if n == 0 or depth <= 0.01:
            return voice.astype(np.float32, copy=False)
        if not conditions.selective_fading:
            return (voice * self._low.step(n, sr, depth, rate)).astype(np.float32)
        low, self._split_zi[0] = signal.sosfilt(self._split[0], voice, zi=self._split_zi[0])
        high, self._split_zi[1] = signal.sosfilt(self._split[1], voice, zi=self._split_zi[1])
        low *= self._low.step(n, sr, depth, rate)
        high *= self._high.step(n, sr, depth, rate * _HIGH_RATE_RATIO)
        return (low + high).astype(np.float32)
