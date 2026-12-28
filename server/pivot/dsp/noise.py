"""Receiver noise for the tuned frequency (spec §4.1.1).

The composite channel noise follows Recommendation ITU-R P.372-18 ("Radio
noise"): what a receiver hears is the power sum of distinct components, each
with its own frequency dependence and audible character:

* **atmospheric** (lightning sferics) — impulsive static crashes; dominant at
  low HF and gone by the top of it,
* **man-made** — mostly Gaussian hash with some power-line buzz and ignition
  ticks in it; dominant from upper HF into VHF,
* **galactic / receiver** — the smooth Gaussian hiss that is all that remains
  at UHF.

:func:`noise_component_weights` resolves the P.372 median figures into relative
powers at a frequency; :class:`NoiseTexture` renders the mix.

A voice channel is ~3 kHz wide, and across that no source's spectrum changes
measurably, so every component reaches the ear with the *same* colour: that of
the receiver's own passband. What tells them apart is how their power moves in
time. The texture therefore adds the components' instantaneous powers into one
envelope and applies it to a single Gaussian stream (a sum of independent
Gaussians is itself Gaussian), then runs that through the receiver filter once.
"""

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy import signal as sp_signal

from pivot.dsp.fading import Fading
from pivot.dsp.filters import cached_butter, normalise_band, rms

# --------------------------------------------------------------------------- #
# ITU-R P.372 noise figures
# --------------------------------------------------------------------------- #

# Median atmospheric noise figure Fam (dB above kT0b) against log10(f/MHz), read
# from the noise-grade-70 curve of P.372-18 Fig. 25b (summer night). Grade 65-75
# is what Fig. 25a maps for mid-latitude land. It is a curve, not a power law:
# skywave sferics hold up through mid HF and collapse above ~10 MHz.
_ATMOSPHERIC_MHZ = (1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 15.0, 20.0, 30.0)
_ATMOSPHERIC_FAM_DB = (70.0, 62.0, 59.0, 54.0, 49.0, 39.5, 25.0, 13.0, -8.0)
_ATMOSPHERIC_LOG_F = tuple(math.log10(f) for f in _ATMOSPHERIC_MHZ)
# Above the last point keep falling at the closing slope of the curve.
_ATMOSPHERIC_TAIL_DB_PER_DECADE = 21.0 / math.log10(20.0 / 30.0)

# Man-made noise, Fam = c - d*log10(f/MHz): P.372-18 Table 1, "Rural" — the
# category closest to a field-deployed set.
_MAN_MADE_C, _MAN_MADE_D = 67.2, 27.7
# Galactic noise (P.372-18 eq. 15). The ionosphere hides it below foF2 and
# attenuates it up to about 3*foF2 (§4.1); 5 MHz is a typical night-time foF2.
_GALACTIC_C, _GALACTIC_D = 52.0, 23.0
_FOF2_MHZ = 5.0
# The set's own noise figure. Dominates at UHF, where external noise is below it.
_RECEIVER_NF_DB = 8.0


@dataclass(frozen=True)
class NoiseWeights:
    """Relative powers of the noise components at one frequency (sum = 1)."""

    atmospheric: float
    man_made: float
    galactic: float  # includes the receiver's own thermal floor


@lru_cache(maxsize=256)
def noise_component_weights(freq_hz: float) -> NoiseWeights:
    """Resolve the ITU-R P.372 median noise figures into relative powers.

    The external noise factors add as powers, plus the receiver's own ``fr - 1``
    (P.372 eq. 1 with a loss-free antenna and feeder). Only the *blend* matters
    here — absolute loudness stays driven by the band curve's SNR (§4.1).
    """
    f_mhz = max(0.1, freq_hz / 1e6)
    lf = math.log10(f_mhz)
    atmospheric_db = float(np.interp(lf, _ATMOSPHERIC_LOG_F, _ATMOSPHERIC_FAM_DB))
    atmospheric_db += _ATMOSPHERIC_TAIL_DB_PER_DECADE * max(0.0, lf - _ATMOSPHERIC_LOG_F[-1])
    sky_visible = min(1.0, max(0.0, math.log(f_mhz / _FOF2_MHZ) / math.log(3.0)))

    p_atmo = 10.0 ** (atmospheric_db / 10.0)
    p_man = 10.0 ** ((_MAN_MADE_C - _MAN_MADE_D * lf) / 10.0)
    p_gal = sky_visible * 10.0 ** ((_GALACTIC_C - _GALACTIC_D * lf) / 10.0)
    p_gal += 10.0 ** (_RECEIVER_NF_DB / 10.0) - 1.0

    total = p_atmo + p_man + p_gal
    return NoiseWeights(
        atmospheric=p_atmo / total,
        man_made=p_man / total,
        galactic=p_gal / total,
    )


# How impulsive atmospheric noise is falls with frequency: near storms arrive as
# separate crashes, while high in HF only a blur of distant ones is left. P.372
# measures this as the voltage deviation Vd (rms over mean envelope; Gaussian
# noise is 1.05 dB). These are the shares of atmospheric power in the steady
# background that give the median Vd of P.372-14 Fig. 25c once converted from
# 200 Hz to a voice bandwidth (Fig. 38): 8.6 dB at 2 MHz, 5.8 at 10, 3.7 at 20.
_CALM_LOG_F = tuple(math.log10(f) for f in (1.6, 2.0, 3.0, 5.0, 7.0, 10.0, 20.0, 30.0))
_CALM_SHARE = (0.025, 0.032, 0.046, 0.068, 0.096, 0.145, 0.335, 0.51)

# A lightning flash is a handful of return strokes some 50 ms apart, each heard
# as a short burst. Flash strengths are log-normal (near and far storms).
_FLASH_RATE_HZ = 1.5
_STROKES_PER_FLASH = 3.0
_STROKE_GAP_S = 0.05
_STROKE_DECAY_S = 0.012  # decay time of the burst's *power*
_FLASH_SIGMA_DB = 5.0

# Split of man-made power. P.372 §6.1 models it as Gaussian; the impulsive part
# it describes alongside is kept small.
_MAN_GAUSSIAN, _MAN_BUZZ, _MAN_TICKS = 0.80, 0.15, 0.05
_TICK_RATE_HZ = 4.0
_TICK_S = 0.25e-3

# Longest stretch rendered in one step: a long AAR buffer is worked through in
# blocks of this so that it ebbs and flows just as the live stream does.
_MAX_BLOCK_S = 0.1


def _lognormal_mean(sigma_db: float) -> float:
    """Mean power of a 0 dB-median log-normal, to normalise it to unit mean."""
    return math.exp((sigma_db * math.log(10.0) / 10.0) ** 2 / 2.0)


@lru_cache(maxsize=64)
def _receiver_filter(low_hz: float, high_hz: float, sample_rate: int) -> tuple[np.ndarray, float]:
    """The receiver passband, and the gain that makes white noise of unit RMS
    come out of it with unit RMS."""
    band = normalise_band(low_hz, high_hz, sample_rate)
    sos = cached_butter(4, band, btype="bandpass", output="sos")
    impulse = np.zeros(sample_rate)
    impulse[0] = 1.0
    response = sp_signal.sosfilt(sos, impulse)
    return sos, 1.0 / math.sqrt(float(np.sum(response * response)))


@lru_cache(maxsize=8)
def _buzz_cycle(sample_rate: int) -> np.ndarray:
    """Unit-mean power envelope of power-line noise, over one exact repeat.

    Line hardware arcs near each voltage peak, so its noise comes in bursts at
    twice the mains frequency (100 Hz on a 50 Hz supply).
    """
    # Smallest whole number of samples spanning whole 100 Hz cycles.
    t = np.arange(sample_rate // math.gcd(sample_rate, 100)) / sample_rate
    cycle = (0.5 + 0.5 * np.cos(2.0 * np.pi * 100.0 * t)) ** 4
    cycle /= cycle.mean()
    cycle.setflags(write=False)
    return cycle


# --------------------------------------------------------------------------- #
# Texture
# --------------------------------------------------------------------------- #


def _ramp(start: float, stop: float, n: int) -> np.ndarray:
    """``np.linspace(start, stop, n, endpoint=False)``, to the same bits.

    Several run for every 20 ms frame of every net, and at that length most of
    ``linspace``'s time goes on handling arguments not used here.
    """
    return np.arange(n) * ((stop - start) / n) + start


class _SlowEnvelope:
    """A scalar Ornstein–Uhlenbeck process sampled once per block.

    Returns a per-sample envelope linearly interpolated from the previous
    block's value, so the modulation is continuous across block boundaries.
    """

    def __init__(self, tau_s: float, sigma: float, mean: float = 0.0) -> None:
        self.tau_s = tau_s
        self.sigma = sigma
        self.mean = mean
        self.value = mean

    def advance(self, n: int, sample_rate: int, rng: np.random.Generator) -> tuple[float, float]:
        """Step over ``n`` samples; returns the values at both ends."""
        prev = self.value
        a = math.exp(-n / sample_rate / self.tau_s)
        self.value = (
            self.mean
            + (prev - self.mean) * a
            + self.sigma * math.sqrt(max(0.0, 1.0 - a * a)) * float(rng.standard_normal())
        )
        return prev, self.value

    def step(self, n: int, sample_rate: int, rng: np.random.Generator) -> np.ndarray:
        prev, now = self.advance(n, sample_rate, rng)
        return _ramp(prev, now, n)

    def step_power(self, n: int, sample_rate: int, rng: np.random.Generator) -> np.ndarray:
        """The process read as decibels, returned as unit-mean power."""
        prev, now = self.advance(n, sample_rate, rng)
        mean = _lognormal_mean(self.sigma)
        return _ramp(10.0 ** (prev / 10.0) / mean, 10.0 ** (now / 10.0) / mean, n)


class _Heterodyne:
    """One slowly drifting interfering carrier with a finite lifetime."""

    _FADE_S = 1.0  # fades in and out rather than clicking on and off

    def __init__(self, rng: np.random.Generator) -> None:
        self.freq_hz = float(rng.uniform(500.0, 2500.0))
        self.drift_hz_s = float(rng.uniform(-0.5, 0.5))
        self.amp = float(rng.uniform(0.5, 1.0))
        self.phase = float(rng.uniform(0.0, 2.0 * np.pi))
        self.age_s = 0.0
        self.life_s = float(rng.uniform(15.0, 45.0))

    def _level(self) -> float:
        return self.amp * min(1.0, max(0.0, min(self.age_s, self.life_s) / self._FADE_S))

    def render(self, t: np.ndarray, sample_rate: int) -> np.ndarray:
        """The tone at times ``t``: consecutive samples counted from zero."""
        n = t.size
        phases = self.phase + 2.0 * np.pi * (self.freq_hz + 0.5 * self.drift_hz_s * t) * t
        dt = n / sample_rate
        self.phase += 2.0 * math.pi * (self.freq_hz + 0.5 * self.drift_hz_s * dt) * dt
        self.phase %= 2.0 * math.pi
        self.freq_hz += self.drift_hz_s * dt
        level = self._level()
        self.age_s += dt
        self.life_s -= dt
        return _ramp(level, self._level(), n) * np.sin(phases)


class NoiseTexture:
    """Stateful noise for one net, continuous across frames (§4.1.1).

    ``render`` returns noise as it leaves the receiver's passband, at unit RMS
    over the long term but *not* re-normalised per frame: static crashes, storm
    surges and interference swells ride above the floor and quiet spells dip
    below it, which is exactly the time variation a real channel has. One
    instance per net keeps every layer and the receiver filter continuous
    between 20 ms frames; a fresh instance renders a whole AAR buffer the same
    way.
    """

    def __init__(self, sample_rate: int, rng: np.random.Generator | None = None) -> None:
        self.sample_rate = sample_rate
        self.rng = rng if rng is not None else np.random.default_rng()
        self._t = 0  # absolute sample counter (keeps oscillators continuous)
        # Storm activity, in dB. Wanders over ~half a minute so a bad patch of
        # static comes and goes.
        self._storm = _SlowEnvelope(tau_s=25.0, sigma=2.0)
        # Man-made activity, in dB: mild ebb and flow of the local hash.
        self._man = _SlowEnvelope(tau_s=12.0, sigma=1.0)
        # Interference swell: induced interference surges rather than droning.
        self._surge = _SlowEnvelope(tau_s=5.0, sigma=0.45, mean=1.0)
        self._sweep_phase = 0.0
        self._stroke_tail = 0.0  # power still ringing from the last stroke
        self._strokes: list[tuple[int, float]] = []  # upcoming (sample, power)
        self._tones: list[_Heterodyne] = []
        self._filter_key: tuple[float, float] | None = None
        self._filter_zi: np.ndarray | None = None
        # Level of the station being received; see SpeechLevel.
        self.speech_level = SpeechLevel(sample_rate)
        # Fading on that station's path to this net's listeners.
        self.fading = Fading(sample_rate, self.rng)

    # -- component power envelopes ------------------------------------------ #

    def _sferics(self, n: int) -> np.ndarray:
        """Unit-mean power of the lightning strokes arriving in this block."""
        sr, rng = self.sample_rate, self.rng
        scale = 1.0 / (
            _FLASH_RATE_HZ * _STROKES_PER_FLASH * _STROKE_DECAY_S * _lognormal_mean(_FLASH_SIGMA_DB)
        )
        for _ in range(rng.poisson(_FLASH_RATE_HZ * n / sr)):
            at = self._t + int(rng.integers(0, n))
            power = scale * 10.0 ** (rng.normal(0.0, _FLASH_SIGMA_DB) / 10.0)
            for _ in range(1 + rng.poisson(_STROKES_PER_FLASH - 1.0)):
                self._strokes.append((at, power * float(rng.exponential())))
                at += int(rng.exponential(_STROKE_GAP_S) * sr)

        impulses = np.zeros(n)
        end = self._t + n
        for at, power in self._strokes:
            if at < end:
                impulses[at - self._t] += power
        self._strokes = [s for s in self._strokes if s[0] >= end]
        decay = math.exp(-1.0 / (sr * _STROKE_DECAY_S))
        env, _ = sp_signal.lfilter([1.0], [1.0, -decay], impulses, zi=[self._stroke_tail * decay])
        self._stroke_tail = float(env[-1])
        return env

    def _atmospheric_power(self, n: int, freq_hz: float) -> np.ndarray:
        """Lightning: a steady background of distant storms plus crashes."""
        calm = float(np.interp(math.log10(freq_hz / 1e6), _CALM_LOG_F, _CALM_SHARE))
        storm = self._storm.step_power(n, self.sample_rate, self.rng)
        return (calm + (1.0 - calm) * self._sferics(n)) * storm

    def _buzz(self, n: int) -> np.ndarray:
        """The next ``n`` samples of the power-line burst envelope."""
        cycle = _buzz_cycle(self.sample_rate)
        start = self._t % cycle.size
        return cycle.take(np.arange(start, start + n), mode="wrap")

    def _man_made_power(self, n: int) -> np.ndarray:
        """Local hash: broadband noise, power-line buzz, ignition ticks."""
        sr, rng = self.sample_rate, self.rng
        power = _MAN_GAUSSIAN + _MAN_BUZZ * self._buzz(n)
        n_ticks = rng.poisson(_TICK_RATE_HZ * n / sr)
        if n_ticks:
            width = max(1, round(_TICK_S * sr))
            unit = _MAN_TICKS * sr / (_TICK_RATE_HZ * width)
            for at in rng.integers(0, n, size=n_ticks):
                power[at : at + width] += unit * float(rng.exponential())
        return power * self._man.step_power(n, sr, rng)

    def _jam_power(self, n: int) -> np.ndarray:
        """Full jammer: an aggressive multi-rate AM warble riding on a strong,
        *continuous* broadband bed — unmistakably deliberate, and nothing
        intelligible survives.

        The bed is the masker: it never gaps, so a listener cannot hear the
        wanted voice through the amplitude dips of the warble (the classic
        "listening in the dips" that lets speech leak through a heavily
        modulated jammer). The warble's peaks tower over it purely for the
        deliberate-jammer character."""
        t = (self._t + np.arange(n)) / self.sample_rate
        am = (
            0.5
            * (1.0 + np.sin(2.0 * np.pi * 90.0 * t))
            * (0.5 + 0.5 * np.sin(2.0 * np.pi * 13.0 * t))
        )
        return 0.4**2 + (1.7 * (0.15 + 0.85 * am)) ** 2

    # -- tones ---------------------------------------------------------------- #

    def _qrm(self, n: int) -> np.ndarray:
        """Persistent drifting heterodynes (HF QRM); tones live for ~half a
        minute then are replaced, so the interfering carriers wander rather
        than re-randomising every frame."""
        while len(self._tones) < 3:
            self._tones.append(_Heterodyne(self.rng))
        t = np.arange(n) / self.sample_rate
        out = sum(tone.render(t, self.sample_rate) for tone in self._tones)
        self._tones = [tone for tone in self._tones if tone.life_s > 0.0]
        return 0.25 * out

    def _sweeper(self, n: int) -> np.ndarray:
        """Swept interfering carrier: 500–2500 Hz and back every 2.5 s."""
        sr = self.sample_rate
        t = (self._t + np.arange(n)) / sr
        triangle = 2.0 * np.abs(((0.4 * t) % 1.0) - 0.5)
        phase = self._sweep_phase + np.cumsum(2.0 * np.pi * (500.0 + 2000.0 * triangle) / sr)
        self._sweep_phase = float(phase[-1] % (2.0 * np.pi))
        return np.sin(phase)

    # -- composite ------------------------------------------------------------ #

    def _receive(self, white: np.ndarray, low_hz: float, high_hz: float) -> np.ndarray:
        """Pass wideband noise through the receiver filter, keeping its state."""
        sos, gain = _receiver_filter(low_hz, high_hz, self.sample_rate)
        if self._filter_key != (low_hz, high_hz):
            self._filter_key = (low_hz, high_hz)
            self._filter_zi = np.zeros((sos.shape[0], 2))
        out, self._filter_zi = sp_signal.sosfilt(sos, white, zi=self._filter_zi)
        return gain * out

    def _render_block(self, n: int, conditions) -> np.ndarray:
        w = noise_component_weights(conditions.freq_hz)
        power = np.full(n, w.galactic)
        if w.man_made > 1e-4:
            power += w.man_made * self._man_made_power(n)
        if w.atmospheric > 1e-4:
            power += w.atmospheric * self._atmospheric_power(n, conditions.freq_hz)
        tones = self._qrm(n) if conditions.qrm else None
        if conditions.interference > 0.0:
            # Instructor-induced interference: a swept carrier over surging
            # noise. It ebbs and flows so trainees hear the channel degrade in
            # waves before deciding to change frequency.
            surge = np.clip(self._surge.step(n, self.sample_rate, self.rng), 0.2, 2.2)
            surge *= conditions.interference
            power += (0.8 * surge) ** 2
            sweep = 0.9 * surge * self._sweeper(n)
            tones = sweep if tones is None else tones + sweep
        if conditions.jammed:
            power = 0.25**2 * power + self._jam_power(n)
            tones = None if tones is None else 0.25 * tones
        out = self._receive(
            np.sqrt(power) * self.rng.standard_normal(n),
            conditions.bandpass_low_hz,
            conditions.bandpass_high_hz,
        )
        self._t += n
        return out if tones is None else out + tones

    def render(self, n: int, conditions) -> np.ndarray:
        """The next ``n`` samples of the net's noise at ~unit long-term RMS."""
        if n <= 0:
            return np.zeros(0, dtype=np.float32)
        block = max(1, int(_MAX_BLOCK_S * self.sample_rate))
        parts = [
            self._render_block(min(block, n - start), conditions) for start in range(0, n, block)
        ]
        return np.concatenate(parts).astype(np.float32)


class SpeechLevel:
    """Running level of the received voice, held through its pauses.

    The noise under a transmission is set against how loud the *speech* is. Each
    live frame is only 20 ms, so measuring it on its own would make the noise
    swell and vanish with every syllable; a real noise floor stays put. Only
    frames within 10 dB of the running level (i.e. speech, not a pause) update
    it; otherwise it relaxes slowly, so a much quieter station is still found.
    """

    _BLOCK_S = 0.02
    _SPEECH_TAU_S = 0.5
    _PAUSE_TAU_S = 5.0
    _START_RMS = 0.1  # ordinary speech from a levelled microphone
    _MIN_RMS = 0.01

    def __init__(self, sample_rate: int) -> None:
        self.sample_rate = sample_rate
        self._block = max(1, int(self._BLOCK_S * sample_rate))
        self._power = self._START_RMS**2

    def track(self, voice: np.ndarray) -> np.ndarray:
        """Consume ``voice``; returns the level (RMS) at each of its samples."""
        starts = np.arange(0, voice.size, self._block)
        if starts.size == 0:
            return np.zeros(0)
        sizes = np.diff(np.append(starts, voice.size))
        powers = np.add.reduceat(np.square(voice, dtype=np.float64), starts) / sizes
        levels = [math.sqrt(self._power)]
        for power, size in zip(powers.tolist(), sizes.tolist(), strict=True):
            tau = self._SPEECH_TAU_S if power > 0.1 * self._power else self._PAUSE_TAU_S
            alpha = 1.0 - math.exp(-size / (self.sample_rate * tau))
            self._power = max(self._MIN_RMS**2, self._power + alpha * (power - self._power))
            levels.append(math.sqrt(self._power))
        return np.interp(np.arange(voice.size), np.append(starts, voice.size), levels)


def add_noise_for_snr(
    voice: np.ndarray,
    noise: np.ndarray,
    snr_db: float,
    level: np.ndarray | float | None = None,
) -> np.ndarray:
    """Mix unit-RMS ``noise`` into ``voice`` at the target ``snr_db``.

    The signal is always carried at full strength; what a worse channel changes
    is how much *competing* noise rides with it. The noise is scaled so
    signal-to-noise equals the band's SNR, so a low SNR (low HF, severe
    interference, jamming) means the noise dominates and *masks* the voice — the
    voice is not turned down, it is buried under the competing hash.

    ``level`` is the RMS of the speech, per sample when it is being tracked over
    a live stream (:class:`SpeechLevel`); by default it is measured over the
    whole buffer.

    The combined stream is then held near the signal's own level, standing in
    for a receiver's AGC: a swamped channel comes back as a wall of noise at
    ordinary loudness (matching the idle floor) rather than an ever-louder blast
    as the noise is piled on — and, crucially, never as a still-clean voice
    sitting quietly on top of the noise. Levelling preserves the signal-to-noise
    ratio, so it changes loudness, not intelligibility.
    """
    if level is None:
        level = rms(voice)
        if level < 1e-9:
            return voice
    noise_ratio = 10.0 ** (-snr_db / 20.0)
    agc = 1.0 / math.sqrt(1.0 + noise_ratio * noise_ratio)
    return ((voice + noise * (level * noise_ratio)) * agc).astype(np.float32)


# Open-squelch idle "hash": the ambient receiver noise floor heard on a tuned
# channel between transmissions. Its loudness tracks the band — a noisy low-HF
# or jammed net hisses hard, clean UHF barely whispers — so an operator can tell
# a live channel from a dead one by ear (§3.2.2). These are RMS amplitudes; the
# idle floor falls between them by the same number of dB for each dB of SNR.
IDLE_NOISE_RMS_NOISY = 0.22  # loudest hiss, at/below the low-HF SNR floor
IDLE_NOISE_RMS_CLEAN = 0.020  # faint hiss on a clean UHF channel
_IDLE_SNR_FLOOR_DB = 6.0
_IDLE_SNR_CEIL_DB = 32.0


def idle_noise_amplitude(snr_db: float, jammed: bool = False) -> float:
    """Target RMS for the idle noise floor at a band's ``snr_db`` (§4.1.1).

    Louder on noisy (low-SNR) bands, quieter on clean ones; jamming pins it to
    the loud end so a jammed net is unmistakably a wall of noise.
    """
    span = _IDLE_SNR_CEIL_DB - _IDLE_SNR_FLOOR_DB
    t = (snr_db - _IDLE_SNR_FLOOR_DB) / span
    t = min(1.0, max(0.0, t))
    level = IDLE_NOISE_RMS_NOISY * (IDLE_NOISE_RMS_CLEAN / IDLE_NOISE_RMS_NOISY) ** t
    if jammed:
        level = max(level, IDLE_NOISE_RMS_NOISY)
    return level
