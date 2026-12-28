"""The layered ITU-R P.372 noise model (spec §4.1.1).

Asserts the defining structural properties: the component blend follows the
P.372 frequency dependence (atmospheric dominates low HF, galactic/receiver
hiss is all that remains at UHF), the texture is continuous and time-varying
across frames, and the instructor's per-net interference/jam layers audibly
load the channel.
"""

from __future__ import annotations

import numpy as np
import pytest
from scipy import signal

from pivot.core.bands import BandProfile
from pivot.dsp.engine import DspEngine
from pivot.dsp.filters import bandpass, rms
from pivot.dsp.noise import NoiseTexture, SpeechLevel, _ramp, noise_component_weights

SR = 16_000
FRAME = 320  # 20 ms


def _conditions(mhz: float, **scenario):
    profile = BandProfile()
    if scenario:
        profile.set_net_scenario(mhz * 1e6, **scenario)
    return profile.conditions_at(mhz * 1e6)


# --- P.372 component weights ------------------------------------------------ #


def test_weights_sum_to_one_across_range():
    for f in (1.6e6, 7e6, 30e6, 145e6, 440e6, 2.4e9):
        w = noise_component_weights(f)
        assert w.atmospheric + w.man_made + w.galactic == pytest.approx(1.0)
        assert min(w.atmospheric, w.man_made, w.galactic) >= 0.0


def test_atmospheric_dominates_low_hf_and_vanishes_above():
    low = noise_component_weights(2e6)
    vhf = noise_component_weights(145e6)
    assert low.atmospheric > 0.5  # lightning rules the bottom of HF
    assert vhf.atmospheric == pytest.approx(0.0, abs=1e-6)


def test_atmospheric_share_collapses_above_mid_hf():
    """Night-time sferics hold up to ~5 MHz (the P.372 curve flattens there),
    then fall away far faster than man-made noise does."""
    shares = [noise_component_weights(f).atmospheric for f in (5e6, 7e6, 10e6, 15e6, 20e6, 30e6)]
    assert all(b < a for a, b in zip(shares, shares[1:], strict=False))
    assert shares[-1] < 0.01


def test_galactic_receiver_floor_dominates_uhf():
    uhf = noise_component_weights(2.4e9)
    assert uhf.galactic > 0.8


def test_man_made_peaks_in_mid_band():
    # Man-made hash outweighs both lightning and the galactic floor around VHF.
    w = noise_component_weights(50e6)
    assert w.man_made > w.atmospheric and w.man_made > w.galactic


# --- texture: continuity and time variation ---------------------------------- #


def test_texture_frames_are_finite_and_calibrated():
    texture = NoiseTexture(SR, np.random.default_rng(1))
    cond = _conditions(14.25)
    frames = [texture.render(FRAME, cond) for _ in range(100)]
    whole = np.concatenate(frames)
    assert np.isfinite(whole).all()
    # Calibrated near unit RMS over time (per-frame RMS may swing — see below).
    assert 0.3 < rms(whole) < 3.0


def test_texture_level_changes_over_time():
    """The channel audibly lives: per-frame energy varies, it never sits at a
    re-normalised constant."""
    texture = NoiseTexture(SR, np.random.default_rng(7))
    cond = _conditions(3.0)  # storm-prone low HF
    levels = np.array([rms(texture.render(FRAME, cond)) for _ in range(150)])
    assert levels.std() / levels.mean() > 0.05


def test_texture_is_continuous_across_frame_boundaries():
    """Two consecutive frames join without a step discontinuity bigger than the
    signal's own sample-to-sample movement allows."""
    texture = NoiseTexture(SR, np.random.default_rng(3))
    cond = _conditions(7.1)
    a = texture.render(FRAME, cond)
    b = texture.render(FRAME, cond)
    step = abs(float(b[0]) - float(a[-1]))
    typical = float(np.mean(np.abs(np.diff(np.concatenate([a, b])))))
    assert step < 20.0 * typical + 0.5


def _vd_db(x):
    """Voltage deviation (P.372 §5): rms over mean of the envelope, in dB."""
    env = np.abs(signal.hilbert(x.astype(np.float64)))
    return 20 * np.log10(np.sqrt(np.mean(env**2)) / np.mean(env))


def test_low_hf_crackles_and_uhf_hisses():
    """The audible signature of the blend: lightning makes low HF impulsive,
    while UHF is the receiver's own Gaussian hiss (Vd = 1.05 dB)."""
    n = 60 * SR
    hf = NoiseTexture(SR, np.random.default_rng(5)).render(n, _conditions(3.0))
    uhf = NoiseTexture(SR, np.random.default_rng(6)).render(n, _conditions(2400.0))
    assert _vd_db(hf) > 2.0
    assert _vd_db(uhf) == pytest.approx(1.05, abs=0.1)


@pytest.mark.parametrize("mhz,expected_vd", [(2.0, 8.6), (5.0, 7.3), (10.0, 5.8), (20.0, 3.7)])
def test_atmospheric_impulsiveness_matches_p372(mhz, expected_vd):
    """The lightning layer alone has the median Vd P.372 gives for its frequency
    (P.372-14 Fig. 25c, converted to a voice bandwidth with Fig. 38)."""
    texture = NoiseTexture(SR, np.random.default_rng(11))
    texture._storm.sigma = 0.0  # Vd describes the noise within one steady spell
    block = SR // 10
    parts = []
    for _ in range(3000):
        parts.append(texture._atmospheric_power(block, mhz * 1e6))
        texture._t += block
    power = np.concatenate(parts)
    assert power.mean() == pytest.approx(1.0, abs=0.2)
    # Gaussian noise under this envelope has a Rayleigh envelope scaled by it.
    vd = 1.05 + 10 * np.log10(power.mean()) - 20 * np.log10(np.sqrt(power).mean())
    assert vd == pytest.approx(expected_vd, abs=0.8)


@pytest.mark.parametrize("mhz", [2.0, 7.1, 14.25, 50.0, 145.5, 440.0])
def test_texture_is_confined_to_the_receiver_passband_at_unit_rms(mhz):
    cond = _conditions(mhz)
    x = NoiseTexture(SR, np.random.default_rng(4)).render(120 * SR, cond)
    assert rms(x) == pytest.approx(1.0, abs=0.25)
    freqs, psd = signal.welch(x, SR, nperseg=1024)
    inside = (freqs > cond.bandpass_low_hz * 0.7) & (freqs < cond.bandpass_high_hz * 1.3)
    assert psd[inside].sum() / psd.sum() > 0.99


def test_20ms_frames_have_no_edge_artefact():
    """Sample-to-sample movement at a frame edge is like that anywhere else, so
    the stream carries no 50 Hz framing buzz."""
    eng = DspEngine(sample_rate=SR)
    cond = _conditions(145.5)
    eng._texture(cond, None).rng = np.random.default_rng(3)
    x = np.concatenate([eng.render_idle_noise(FRAME, cond) for _ in range(1500)])
    step = np.square(np.diff(x.astype(np.float64)))
    assert step[FRAME - 1 :: FRAME].mean() / step.mean() == pytest.approx(1.0, abs=0.25)


def test_interference_layer_loads_the_channel():
    cond_clean = _conditions(145.5)
    cond_hit = _conditions(145.5, interference=1.0)
    clean = NoiseTexture(SR, np.random.default_rng(2)).render(SR, cond_clean)
    hit = NoiseTexture(SR, np.random.default_rng(2)).render(SR, cond_hit)
    assert rms(hit) > rms(clean)


def test_jam_layer_is_strongly_modulated():
    """The jammer warble has far more envelope movement than the plain floor."""
    cond_clean = _conditions(145.5)
    cond_jam = _conditions(145.5, jammed=True)

    def env_var(x):
        env = np.abs(x.astype(np.float64))
        # ~2 ms smoothing: short enough to resolve the 90 Hz warble.
        k = SR // 500
        env = np.convolve(env, np.ones(k) / k, mode="valid")
        return env.std() / env.mean()

    clean = NoiseTexture(SR, np.random.default_rng(4)).render(SR, cond_clean)
    jam = NoiseTexture(SR, np.random.default_rng(4)).render(SR, cond_jam)
    assert env_var(jam) > 1.8 * env_var(clean)


# --- engine integration ------------------------------------------------------ #


def test_engine_reuses_texture_per_net_and_prunes():
    eng = DspEngine(sample_rate=SR)
    cond = _conditions(14.25)
    t1 = eng._texture(cond, None)
    t2 = eng._texture(cond, None)
    assert t1 is t2  # same net -> same continuous texture
    other = eng._texture(_conditions(145.5), None)
    assert other is not t1


def test_engine_seeded_rng_stays_deterministic():
    eng = DspEngine(sample_rate=SR)
    cond = _conditions(14.25)
    a = eng.render_idle_noise(FRAME, cond, rng=np.random.default_rng(9))
    b = eng.render_idle_noise(FRAME, cond, rng=np.random.default_rng(9))
    assert np.array_equal(a, b)


def test_idle_noise_louder_with_interference():
    eng = DspEngine(sample_rate=SR)
    rng = np.random.default_rng(8)
    quiet = eng.render_idle_noise(SR, _conditions(145.5), rng=rng)
    loud = eng.render_idle_noise(
        SR, _conditions(145.5, interference=1.0), rng=np.random.default_rng(8)
    )
    assert rms(loud) > rms(quiet)


def test_clear_render_degrades_with_interference():
    """Acceptance: induced interference buries the voice, pushing trainees to
    change frequency."""
    from pivot.core.crypto import Reception
    from pivot.dsp.engine import render_reception

    t = np.arange(SR) / SR
    voice = (0.5 * np.sin(2 * np.pi * 440 * t) * np.clip(np.sin(2 * np.pi * 3 * t), 0, 1)).astype(
        np.float32
    )

    def corr(x):
        a = x - x.mean()
        b = voice - voice.mean()
        return float(np.sum(a * b) / np.sqrt(np.sum(a * a) * np.sum(b * b)))

    clean = render_reception(
        Reception.CLEAR, voice, _conditions(145.5), sample_rate=SR, rng=np.random.default_rng(1)
    )
    hit = render_reception(
        Reception.CLEAR,
        voice,
        _conditions(145.5, interference=1.0),
        sample_rate=SR,
        rng=np.random.default_rng(1),
    )
    assert corr(clean) > corr(hit)


def _voiced(seconds=2.0):
    t = np.arange(int(seconds * SR)) / SR
    return (0.5 * np.sin(2 * np.pi * 440 * t) * np.clip(np.sin(2 * np.pi * 3 * t), 0, 1)).astype(
        np.float32
    )


def _abs_corr(x, voice):
    a = x[: voice.size] - x[: voice.size].mean()
    b = voice - voice.mean()
    return abs(float(np.sum(a * b) / np.sqrt(np.sum(a * a) * np.sum(b * b))))


def test_jamming_buries_the_voice():
    """Acceptance: with jamming on, the full-strength voice is masked by
    competing noise to the point of being essentially inaudible — not a still-
    clean layer sitting quietly over the hash (spec §4.2)."""
    from pivot.core.crypto import Reception
    from pivot.dsp.engine import render_reception

    voice = _voiced()
    clean = render_reception(
        Reception.CLEAR, voice, _conditions(145.5), sample_rate=SR, rng=np.random.default_rng(1)
    )
    jammed = render_reception(
        Reception.CLEAR, voice, _conditions(145.5, jammed=True), sample_rate=SR, rng=np.random.default_rng(1)
    )
    hit = render_reception(
        Reception.CLEAR,
        voice,
        _conditions(145.5, interference=1.0),
        sample_rate=SR,
        rng=np.random.default_rng(1),
    )

    # The clean channel carries the voice; the jammed one barely correlates.
    assert _abs_corr(clean, voice) > 0.4
    assert _abs_corr(jammed, voice) < 0.1
    # Jamming buries the voice at least as hard as the strongest interference.
    assert _abs_corr(jammed, voice) <= _abs_corr(hit, voice)


def test_masking_is_competing_noise_not_a_louder_blast():
    """Burying the voice must come from competing noise, not from cranking the
    gain: the receiver's AGC keeps a jammed render near the clean render's
    loudness rather than an ear-splitting wall many times louder (spec §4.1.1)."""
    from pivot.core.crypto import Reception
    from pivot.dsp.engine import render_reception

    voice = _voiced()
    clean = render_reception(
        Reception.CLEAR, voice, _conditions(145.5), sample_rate=SR, rng=np.random.default_rng(2)
    )
    jammed = render_reception(
        Reception.CLEAR, voice, _conditions(145.5, jammed=True), sample_rate=SR, rng=np.random.default_rng(2)
    )
    assert rms(jammed) <= 2.0 * rms(clean)


def test_jammer_leaves_no_gap_to_hear_voice_through():
    """The jammer is a *continuous* masker: even its best short window barely
    tracks the voice, so there is no amplitude dip a listener could hear the
    speech through (regression for a heavily-modulated jammer that gaps)."""
    from pivot.core.crypto import Reception
    from pivot.dsp.engine import render_reception
    from pivot.dsp.filters import bandpass

    voice = _voiced(3.0)
    out = render_reception(
        Reception.CLEAR, voice, _conditions(145.5, jammed=True), sample_rate=SR, rng=np.random.default_rng(1)
    )
    vb = bandpass(voice, 300.0, 3000.0, SR)
    ob = bandpass(out[: voice.size], 300.0, 3000.0, SR)
    W = int(0.04 * SR)
    worst = 0.0
    for i in range(vb.size // W):
        a, b = vb[i * W : (i + 1) * W], ob[i * W : (i + 1) * W]
        if rms(a) < 1e-3:
            continue
        aa, bb = a - a.mean(), b - b.mean()
        d = np.sqrt(np.sum(aa * aa) * np.sum(bb * bb))
        if d > 1e-9:
            worst = max(worst, abs(float(np.sum(aa * bb) / d)))
    assert worst < 0.35


def test_jammed_render_masks_even_with_stale_shallow_snr():
    """A recording captured before the deep-jam model still masks on playback:
    the engine clamps the SNR whenever ``jammed`` is set, so a stored shallow
    figure cannot let the voice back through (robust to old recordings)."""
    from dataclasses import replace

    from pivot.core.crypto import Reception
    from pivot.dsp.engine import render_reception

    voice = _voiced()
    fresh = render_reception(
        Reception.CLEAR, voice, _conditions(145.5, jammed=True), sample_rate=SR, rng=np.random.default_rng(1)
    )
    stale = render_reception(
        Reception.CLEAR,
        voice,
        replace(_conditions(145.5, jammed=True), snr_db=-6.0),  # legacy profile
        sample_rate=SR,
        rng=np.random.default_rng(1),
    )
    assert _abs_corr(fresh, voice) < 0.15
    assert _abs_corr(stale, voice) < 0.15


def test_add_noise_for_snr_agc_holds_output_level():
    """``add_noise_for_snr`` levels the combined stream to the signal's own RMS:
    a deeply negative SNR piles on masking noise without the output ever growing
    louder than the signal it carries, and a clean channel is left untouched."""
    from pivot.dsp.filters import rms as _rms
    from pivot.dsp.noise import add_noise_for_snr

    voice = 0.3 * np.random.default_rng(0).standard_normal(SR)
    noise = np.random.default_rng(1).standard_normal(SR)
    sig = _rms(voice)
    for snr_db in (40.0, 0.0, -20.0, -40.0):
        assert _rms(add_noise_for_snr(voice, noise, snr_db)) <= sig * 1.05
    # A clean (high-SNR) channel comes back at essentially the signal's level.
    assert _rms(add_noise_for_snr(voice, noise, 40.0)) == pytest.approx(sig, rel=0.05)


@pytest.mark.parametrize("sample_rate", [8_000, 11_025, 16_000, 44_100])
def test_buzz_is_a_continuous_100_hz_burst_train(sample_rate):
    """The looped cycle continues across any frame size and offset (including at
    rates that are not a multiple of 100 Hz), with unit mean power."""
    texture = NoiseTexture(sample_rate, np.random.default_rng(5))
    for n in (1, 7, 333, sample_rate // 50, sample_rate):
        t = (texture._t + np.arange(n)) / sample_rate
        shape = (0.5 + 0.5 * np.cos(2.0 * np.pi * 100.0 * t)) ** 4
        np.testing.assert_allclose(texture._buzz(n), shape * 256 / 70, atol=1e-6)
        texture._t += n
    assert texture._buzz(sample_rate).mean() == pytest.approx(1.0)


# --- P.372 figures ------------------------------------------------------------ #


def _ratio_db(a, b):
    return 10 * np.log10(a / b)


def test_component_ratios_match_the_p372_figures():
    """Atmospheric (Fig. 25b, grade 70) against rural man-made (Table 1)."""
    for mhz, atmospheric_fam in ((2.0, 62.0), (5.0, 54.0), (10.0, 39.5), (20.0, 13.0)):
        w = noise_component_weights(mhz * 1e6)
        man_made_fam = 67.2 - 27.7 * np.log10(mhz)
        assert _ratio_db(w.atmospheric, w.man_made) == pytest.approx(
            atmospheric_fam - man_made_fam, abs=0.01
        )


def test_galactic_noise_is_hidden_below_fof2():
    """Below foF2 only the receiver's own noise (8 dB figure) is left in the
    galactic term; well above it the galactic figure applies in full."""
    receiver = 10**0.8 - 1
    low, high = noise_component_weights(4e6), noise_component_weights(30e6)
    man_low = 10 ** ((67.2 - 27.7 * np.log10(4.0)) / 10)
    man_high = 10 ** ((67.2 - 27.7 * np.log10(30.0)) / 10)
    assert low.galactic / low.man_made == pytest.approx(receiver / man_low)
    galactic = 10 ** ((52.0 - 23.0 * np.log10(30.0)) / 10)
    assert high.galactic / high.man_made == pytest.approx((galactic + receiver) / man_high)


# --- the noise under a live transmission ---------------------------------------- #


def _live(eng, voice, cond):
    return np.concatenate(
        [eng.render_clear(voice[i : i + FRAME], cond) for i in range(0, voice.size, FRAME)]
    )


def test_live_noise_floor_holds_through_speech_pauses():
    """The floor does not pump with the voice from one 20 ms frame to the next."""
    rng = np.random.default_rng(1)
    voice = (0.1 * rng.standard_normal(6 * SR)).astype(np.float32)
    voice[2 * SR : 4 * SR] = 0.0
    cond = _conditions(145.5)
    out = _live(DspEngine(sample_rate=SR), voice, cond)
    pause = out[2 * SR + FRAME : 4 * SR]
    speech_rms = rms(bandpass(voice[: 2 * SR], cond.bandpass_low_hz, cond.bandpass_high_hz, SR))
    expected = speech_rms * 10 ** (-cond.snr_db / 20)
    assert rms(pause) == pytest.approx(expected, rel=0.35)
    early, late = pause[: pause.size // 4], pause[-pause.size // 4 :]
    assert rms(late) == pytest.approx(rms(early), rel=0.35)


def test_live_transmission_continues_the_nets_texture():
    eng = DspEngine(sample_rate=SR)
    cond = _conditions(14.25)
    eng.render_idle_noise(FRAME, cond)
    texture = eng._texture(cond, None)
    eng.render_clear(np.full(FRAME, 0.1, dtype=np.float32), cond)
    eng.render_hash(np.full(FRAME, 0.1, dtype=np.float32), cond)
    assert texture._t == 3 * FRAME


def test_noise_off_listener_does_not_consume_the_nets_noise():
    eng = DspEngine(sample_rate=SR)
    cond = _conditions(14.25)
    texture = eng._texture(cond, None)
    eng.render_clear(np.full(FRAME, 0.1, dtype=np.float32), cond.without_noise())
    assert texture._t == 0


def test_speech_level_finds_a_quiet_station_and_ignores_framing():
    voice = (0.02 * np.random.default_rng(2).standard_normal(15 * SR)).astype(np.float32)
    whole = SpeechLevel(SR).track(voice)
    assert whole[-1] == pytest.approx(0.02, rel=0.2)
    framed = SpeechLevel(SR)
    parts = [framed.track(voice[i : i + FRAME]) for i in range(0, voice.size, FRAME)]
    np.testing.assert_allclose(np.concatenate(parts), whole)


def test_ramp_is_linspace_to_the_bit():
    rng = np.random.default_rng(5)
    for n in (1, 7, 320, 1600):
        for start, stop in [(0.0, 0.0), (0.4, 0.4), *rng.normal(size=(200, 2)).tolist()]:
            expected = np.linspace(start, stop, n, endpoint=False)
            np.testing.assert_array_equal(_ramp(start, stop, n), expected)
