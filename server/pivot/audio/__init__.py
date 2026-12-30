"""Audio plane: recording tap, per-listener mixing, and playback.

* :mod:`pivot.audio.recording` — writes the clean, pre-DSP per-station WAV that
  is the single source of audio truth (spec §3.5.1, §4.5).
* :mod:`pivot.audio.render` — turns a stored event back into audio for AAR
  Clean/Dirty playback (§3.6.3, §4.5).
* :mod:`pivot.audio.mixer` — groups listeners by what they hear and mixes each
  live frame (spec §6.3, Appendix A).
"""
