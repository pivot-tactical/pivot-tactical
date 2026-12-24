"""Tests for the DSP engine (spec §4).

These assert *behavioural* properties (length preservation, boundedness,
determinism) and the spec's defining audio characteristics: noise worsens toward
low HF (acceptance #4), and the encrypted hash is unintelligible yet follows
speech cadence (acceptance #10).
"""

import numpy as np
import pytest

from pivot.core.bands import BandProfile
from pivot.core.crypto import Reception
from pivot.dsp.engine import DspEngine, render_reception
from pivot.dsp.hash_gen import encrypted_hash, envelope_follower
from pivot.dsp.tone import crypto_sync_tone, ptt_click, squelch_tail

SR = 16_000


def speech_like(seconds=1.0, sr=SR, seed=0):
    """A voiced signal with syllable-rate amplitude cadence (a stand-in voice)."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * sr)) / sr
    # Formant-ish tones.
    voice = (
        np.sin(2 * np.pi * 220 * t)
        + 0.5 * np.sin(2 * np.pi * 600 * t)
        + 0.3 * np.sin(2 * np.pi * 1500 * t)
    )
    # Syllable cadence at ~4 Hz with pauses.
    cadence = np.clip(np.sin(2 * np.pi * 4 * t), 0, 1) ** 0.5
    voice = voice * cadence + 0.01 * rng.standard_normal(t.size)
    return (voice / np.max(np.abs(voice))).astype(np.float32)


def norm_corr(a, b):
    a = a[: min(len(a), len(b))].astype(np.float64)
    b = b[: min(len(a), len(b))].astype(np.float64)
    a = a - a.mean()
    b = b - b.mean()
    denom = np.sqrt(np.sum(a * a) * np.sum(b * b))
    return float(np.sum(a * b) / denom) if denom > 1e-9 else 0.0


# --- clear render ---------------------------------------------------------- #


def test_clear_render_preserves_length_and_bounds():
    voice = speech_like()
    profile = BandProfile()
    out = render_reception(Reception.CLEAR, voice, profile.conditions_at(145e6), sample_rate=SR)
    assert out.shape == voice.shape
    assert np.isfinite(out).all()
    assert np.max(np.abs(out)) <= 1.0 + 1e-5


def test_render_is_deterministic_with_seed():
    voice = speech_like()
    cond = BandProfile().conditions_at(14e6)
    a = render_reception(Reception.CLEAR, voice, cond, sample_rate=SR, rng=np.random.default_rng(42))
    b = render_reception(Reception.CLEAR, voice, cond, sample_rate=SR, rng=np.random.default_rng(42))
    assert np.array_equal(a, b)


def test_uhf_cleaner_than_low_hf():
    """Acceptance #4: UHF render tracks the clean voice better than low HF."""
    voice = speech_like()
    profile = BandProfile()
    uhf = render_reception(
        Reception.CLEAR, voice, profile.conditions_at(440e6), sample_rate=SR, rng=np.random.default_rng(7)
    )
    low_hf = render_reception(
        Reception.CLEAR, voice, profile.conditions_at(2e6), sample_rate=SR, rng=np.random.default_rng(7)
    )
    assert norm_corr(uhf, voice) > norm_corr(low_hf, voice)


# --- encrypted hash -------------------------------------------------------- #


def test_envelope_follower_tracks_cadence():
    voice = speech_like()
    env = envelope_follower(voice, SR)
    assert env.shape == voice.shape
    assert 0.0 <= env.min() and env.max() <= 1.0 + 1e-6
    # The envelope correlates with the rectified voice it was derived from.
    assert norm_corr(env, np.abs(voice)) > 0.5


def test_hash_is_unintelligible_but_follows_cadence():
    """Acceptance #10: cypher→plain garble follows cadence, not content."""
    voice = speech_like()
    rng = np.random.default_rng(11)
    hashed = encrypted_hash(voice, SR, rng)
    # Waveform correlation with the source is near zero (content destroyed)...
    assert abs(norm_corr(hashed, voice)) < 0.1
    # ...but the loudness envelope still tracks the speech cadence.
    assert norm_corr(envelope_follower(hashed, SR), envelope_follower(voice, SR)) > 0.4


def test_hash_render_less_intelligible_than_clear():
    voice = speech_like()
    cond = BandProfile().conditions_at(145e6)
    clear = render_reception(Reception.CLEAR, voice, cond, sample_rate=SR, rng=np.random.default_rng(5))
    hashed = render_reception(Reception.HASH, voice, cond, sample_rate=SR, rng=np.random.default_rng(5))
    assert norm_corr(clear, voice) > norm_corr(hashed, voice)


# --- collisions ------------------------------------------------------------ #


def test_plain_collision_mixes_voices():
    a = speech_like(seed=1)
    b = speech_like(seed=2)
    cond = BandProfile().conditions_at(145e6)
    engine = DspEngine(SR)
    out = engine.render(
        Reception.PLAIN_COLLISION, voices=[a, b], conditions=cond, rng=np.random.default_rng(0)
    )
    assert out.shape == a.shape
    # The mix correlates with neither source as strongly as a clean render would.
    assert norm_corr(out, a) < 0.9 and norm_corr(out, b) < 0.9


def test_crypto_jam_has_requested_length_and_is_noise():
    voice = speech_like()
    cond = BandProfile().conditions_at(14e6)
    engine = DspEngine(SR)
    out = engine.render(Reception.CRYPTO_JAM, voice, conditions=cond, rng=np.random.default_rng(0))
    assert out.shape == voice.shape
    assert abs(norm_corr(out, voice)) < 0.1


def test_silence_render_is_zeros():
    voice = speech_like()
    cond = BandProfile().conditions_at(14e6)
    out = DspEngine(SR).render(Reception.SILENCE, voice, conditions=cond)
    assert np.array_equal(out, np.zeros_like(voice))


def test_with_transients_extends_buffer():
    voice = speech_like(seconds=0.25)
    cond = BandProfile().conditions_at(2e6)
    plain = render_reception(Reception.CLEAR, voice, cond, sample_rate=SR, rng=np.random.default_rng(0))
    wrapped = render_reception(
        Reception.CLEAR, voice, cond, sample_rate=SR, rng=np.random.default_rng(0), with_transients=True
    )
    assert wrapped.size > plain.size  # click + tail added


# --- crypto sync tone ------------------------------------------------------ #


def test_crypto_sync_tone_duration():
    tone = crypto_sync_tone(SR, preset="ky57")
    assert abs(tone.size / SR - 0.30) < 0.01
    assert np.max(np.abs(tone)) <= 1.0


@pytest.mark.parametrize("preset", ["ky57", "single", "sweep"])
def test_crypto_sync_tone_presets(preset):
    tone = crypto_sync_tone(SR, preset=preset)
    assert tone.size > 0 and np.isfinite(tone).all()


def test_ptt_click_duration_and_bounds():
    click = ptt_click(SR, level=0.5)
    assert click.size == int(SR * 0.012)
    assert np.isfinite(click).all()
    assert np.max(np.abs(click)) > 0.0

    # check minimum size
    short_click = ptt_click(10)
    assert short_click.size == 1


def test_squelch_tail_duration_and_bounds():
    tail = squelch_tail(SR, tail_ms=10.0, level=0.08)
    assert tail.size == int(SR * 10.0 / 1000.0)
    assert np.isfinite(tail).all()
    assert np.max(np.abs(tail)) > 0.0


# --- ptt click ------------------------------------------------------------- #


def test_ptt_click_length_and_decay():
    click = ptt_click(SR)
    # Expected length: max(1, int(16000 * 0.012)) = 192
    assert click.size == 192
    assert np.isfinite(click).all()
    # verify decay by checking that energy in first half is much greater than second half
    half = click.size // 2
    assert np.sum(click[:half] ** 2) > 10 * np.sum(click[half:] ** 2)


def test_ptt_click_level():
    click1 = ptt_click(SR, level=0.5)
    click2 = ptt_click(SR, level=1.0)
    assert np.allclose(click1 * 2, click2)


# --- fading ---------------------------------------------------------------- #
import dataclasses

from pivot.dsp.fading import Fading, FadingEnvelope


def test_fading_envelope_empty():
    rng = np.random.default_rng(0)
    gain = FadingEnvelope(rng).step(0, SR, 20.0, 1.0)
    assert gain.size == 0
    assert np.array_equal(gain, np.array([], dtype=np.float32))


def test_fading_envelope_zero_depth():
    rng = np.random.default_rng(0)
    gain = FadingEnvelope(rng).step(SR, SR, 0.0, 1.0)
    assert gain.shape == (SR,)
    assert np.allclose(gain, 1.0)


def test_fading_envelope_determinism():
    rng1 = np.random.default_rng(42)
    gain1 = FadingEnvelope(rng1).step(SR, SR, 20.0, 1.0)

    rng2 = np.random.default_rng(42)
    gain2 = FadingEnvelope(rng2).step(SR, SR, 20.0, 1.0)

    assert np.array_equal(gain1, gain2)


def test_fading_envelope_distribution():
    rng = np.random.default_rng(0)
    # Generate long enough gain to check distribution stats
    depth = 20.0
    # Increase duration to ensure we hit deep fades (which are rare by nature of the distribution)
    gain = FadingEnvelope(rng).step(SR * 30, SR, depth, 1.0)
    assert gain.shape == (SR * 30,)
    assert np.all(gain >= 0)

    gain_db = 20.0 * np.log10(gain + 1e-9)
    assert np.max(gain_db) <= 3.0 + 1e-5  # max is 3dB boost

    # Check that significant dips occur, approaching -depth (at least half depth)
    assert np.min(gain_db) < -depth * 0.5
    # Ensure it's clipped at -depth
    assert np.min(gain_db) >= -depth - 1e-5


def test_fading_empty_signal():
    cond = BandProfile().conditions_at(145e6)
    rng = np.random.default_rng(0)
    out = Fading(SR, rng).apply(np.array([], dtype=np.float32), cond)
    assert out.size == 0


def test_fading_bypassed_when_depth_is_zero():
    voice = speech_like()
    cond = BandProfile().conditions_at(145e6)
    cond = dataclasses.replace(cond, fading_depth_db=0.0)
    rng = np.random.default_rng(0)
    out = Fading(SR, rng).apply(voice, cond)
    assert np.array_equal(out, voice)


def test_fading_non_selective():
    voice = speech_like(seconds=20.0)  # long enough for several slow fades
    cond = BandProfile().conditions_at(145e6)
    cond = dataclasses.replace(cond, fading_depth_db=20.0, selective_fading=False)
    rng = np.random.default_rng(0)
    out = Fading(SR, rng).apply(voice, cond)
    assert out.shape == voice.shape
    assert not np.array_equal(out, voice)

    rms_diff = np.sqrt(np.mean((out - voice) ** 2))
    assert rms_diff > 0.05

    env_in = envelope_follower(voice, SR)
    env_out = envelope_follower(out, SR)
    assert norm_corr(env_out, env_in) < 0.98


def test_fading_selective():
    voice = speech_like(seconds=20.0)  # long enough for several slow fades
    cond = BandProfile().conditions_at(14e6)  # HF band
    cond = dataclasses.replace(cond, fading_depth_db=20.0, selective_fading=True)
    rng = np.random.default_rng(0)
    out = Fading(SR, rng).apply(voice, cond)
    assert out.shape == voice.shape
    assert not np.array_equal(out, voice)

    rms_diff = np.sqrt(np.mean((out - voice) ** 2))
    assert rms_diff > 0.05

    env_in = envelope_follower(voice, SR)
    env_out = envelope_follower(out, SR)
    assert norm_corr(env_out, env_in) < 0.98


def test_fading_is_the_same_curve_however_it_is_framed():
    """Live 20 ms frames and one whole AAR buffer get the same fade."""
    whole = FadingEnvelope(np.random.default_rng(3)).step(10 * SR, SR, 20.0, 0.5)
    env = FadingEnvelope(np.random.default_rng(3))
    framed = np.concatenate([env.step(320, SR, 20.0, 0.5) for _ in range(500)])
    np.testing.assert_allclose(framed, whole, rtol=1e-6)


@pytest.mark.parametrize("mhz", [3.0, 14.25, 50.0, 145.0])
def test_live_voice_does_not_jump_at_frame_edges(mhz):
    """Fading is continuous over a live transmission: the voice level moves no
    more at a 20 ms frame edge than a slow fade can (regression: every frame
    drew its own fade, jumping ~11 dB at each edge on low HF)."""
    cond = dataclasses.replace(BandProfile().conditions_at(mhz * 1e6), snr_db=60.0)
    eng = DspEngine(sample_rate=SR)
    eng._texture(cond, None).fading = Fading(SR, np.random.default_rng(5))
    voice = (0.14 * np.sin(2 * np.pi * 800 * np.arange(20 * SR) / SR)).astype(np.float32)
    out = np.concatenate(
        [eng.render_clear(voice[i : i + 320], cond) for i in range(0, voice.size, 320)]
    )
    # 5 ms is a whole number of 800 Hz cycles, so each level is exact.
    level_db = 10 * np.log10(np.square(out, dtype=np.float64).reshape(-1, 80).mean(axis=1))
    steps = np.abs(np.diff(level_db[4:]))
    assert steps[3::4].mean() < 0.5
    assert np.ptp(level_db[4:]) > 1.0  # and it does still fade


def test_selective_fading_split_does_not_colour_the_voice():
    """With no fade in progress the two halves recombine to a flat response."""
    fading = Fading(SR, np.random.default_rng(0))
    for env in (fading._low, fading._high):
        env.step = lambda n, *_: np.ones(n)
    impulse = np.zeros(SR, dtype=np.float32)
    impulse[0] = 1.0
    out = fading.apply(impulse, BandProfile().conditions_at(5e6))
    np.testing.assert_allclose(np.abs(np.fft.rfft(out))[1:-1], 1.0, atol=1e-3)


def test_a_fade_sinks_the_voice_into_a_steady_floor():
    """The noise floor does not follow the voice down as it fades."""
    cond = dataclasses.replace(BandProfile().conditions_at(145.5e6), fading_depth_db=20.0)
    voice = (0.1 * np.random.default_rng(1).standard_normal(4 * SR)).astype(np.float32)
    levels = []
    for gain in (1.0, 0.0):
        eng = DspEngine(sample_rate=SR)
        texture = eng._texture(cond, None)
        texture.rng = np.random.default_rng(2)
        texture.fading._low.step = lambda n, *_, g=gain: np.full(n, g)
        eng.render_clear(voice, cond)
        levels.append(texture.speech_level.track(voice)[-1])
    assert levels[0] == levels[1]


def test_soft_clip_bounds_and_linearity():
    from pivot.dsp.filters import soft_clip

    # Test extreme values are soft-clipped within [-1, 1] bounds
    x = np.array([-10.0, -2.0, -1.0, 0.0, 1.0, 2.0, 10.0], dtype=np.float32)
    y = soft_clip(x)

    assert y.dtype == np.float32
    assert np.all(y >= -1.0)
    assert np.all(y <= 1.0)
    assert np.isclose(y[0], -1.0, atol=1e-4)
    assert np.isclose(y[-1], 1.0, atol=1e-4)

    # Test small signals remain largely unmodified (linear region)
    x_small = np.array([-0.1, 0.0, 0.1], dtype=np.float32)
    y_small = soft_clip(x_small)
    assert np.allclose(x_small, y_small, atol=0.01)


def test_pivot_dsp_exports():
    """Every name in pivot.dsp.__all__ is importable, and the public API is covered."""
    import pivot.dsp

    expected = {
        "DspEngine",
        "render_reception",
        "encrypted_hash",
        "envelope_follower",
        "crypto_sync_tone",
    }
    assert expected <= set(pivot.dsp.__all__)
    for name in pivot.dsp.__all__:
        assert hasattr(pivot.dsp, name), f"__all__ lists {name!r} but it is not exported"
