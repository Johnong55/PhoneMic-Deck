import threading
import numpy as np
from scipy.signal import butter, sosfilt

PRESET_ORDER = ["off", "anime", "female", "oneesan", "chibi", "deep"]

VOICE_PRESETS = {
    "off": {
        "id": "off",
        "label": "Giọng Gốc",
        "pitch": 0.0,
        "formant": 1.0,
        "brightness": 0.0,
        "hp_hz": 0.0,
    },
    "anime": {
        "id": "anime",
        "label": "Anime Cute",
        "pitch": 7.5,
        "formant": 1.28,
        "brightness": 3.5,
        "hp_hz": 180.0,
    },
    "female": {
        "id": "female",
        "label": "Nữ Tự Nhiên",
        "pitch": 5.5,
        "formant": 1.19,
        "brightness": 2.0,
        "hp_hz": 160.0,
    },
    "oneesan": {
        "id": "oneesan",
        "label": "Chị Gái",
        "pitch": 4.0,
        "formant": 1.14,
        "brightness": 1.0,
        "hp_hz": 140.0,
    },
    "chibi": {
        "id": "chibi",
        "label": "Loli / Chibi",
        "pitch": 9.5,
        "formant": 1.35,
        "brightness": 4.0,
        "hp_hz": 200.0,
    },
    "deep": {
        "id": "deep",
        "label": "Quỷ Trầm",
        "pitch": -5.0,
        "formant": 0.84,
        "brightness": -2.0,
        "hp_hz": 70.0,
    },
}


def get_presets_list():
    return [dict(VOICE_PRESETS[pid]) for pid in PRESET_ORDER]


def _make_high_shelf_sos(sr: float, fc: float, gain_db: float, q: float = 0.707) -> np.ndarray:
    """RBJ Audio EQ Cookbook high-shelf biquad returned as (1, 6) SOS array."""
    if abs(gain_db) < 0.05:
        return np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * fc / sr
    cos_w0 = np.cos(w0)
    sin_w0 = np.sin(w0)
    alpha = sin_w0 / (2.0 * q)
    two_sqrt_a_alpha = 2.0 * np.sqrt(a) * alpha

    b0 = a * ((a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cos_w0)
    b2 = a * ((a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cos_w0)
    a2 = (a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha

    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


class RealtimeVoiceChanger:
    """
    Low-latency streaming Male -> Anime/Female Voice Changer using:
      - 2x decimation (48 kHz -> 24 kHz) with stateful anti-alias Butterworth filter
      - Overlap-add Phase Vocoder pitch shifting (vectorized NumPy)
      - Real-cepstrum spectral envelope extraction & independent formant warping
      - Sibilance preservation above 5.5 kHz
      - Smooth RMS noise gate, high-pass filter, high-shelf brightness EQ & soft limiter
    """

    IN_SR = 48000
    PROC_SR = 24000
    FFT_SIZE = 1024
    HOP = 256  # 10.67 ms at 24 kHz

    def __init__(self, preset: str = "off", pitch: float = None, formant: float = None):
        self._lock = threading.Lock()

        self.preset = "off"
        self.pitch = 0.0
        self.formant = 1.0
        self.brightness = 0.0
        self.hp_hz = 0.0

        # Windowing (normalized Hann for exact COLA at N=1024, hop=256)
        win = np.hanning(self.FFT_SIZE + 1)[:-1].astype(np.float32)
        self._win = win
        # Sum of w^2 over hop spacing is 1.5 for Hann with 75% overlap
        self._ola_norm = float(np.sum((win ** 2)[:: self.HOP]))

        self._n_bins = self.FFT_SIZE // 2 + 1
        self._bins = np.arange(self._n_bins, dtype=np.float32)
        self._freqs = self._bins * (self.PROC_SR / float(self.FFT_SIZE))
        self._expected_phase_adv = (2.0 * np.pi * self.HOP * self._bins / float(self.FFT_SIZE)).astype(np.float32)

        # Smooth low-quefrency cepstral lifter (keeps formant envelope, removes male harmonics)
        lifter = np.zeros(self.FFT_SIZE, dtype=np.float32)
        q_flat = 16
        q_cut = 30
        lifter[0] = 1.0
        for q in range(1, q_cut):
            if q <= q_flat:
                w = 1.0
            else:
                w = 0.5 * (1.0 + np.cos(np.pi * (q - q_flat) / float(q_cut - q_flat)))
            lifter[q] = w
            lifter[self.FFT_SIZE - q] = w
        self._lifter = lifter

        # High-frequency sibilance blend (0 below 5.2 kHz -> 0.8 above 7.8 kHz)
        self._sib_blend = np.clip((self._freqs - 5200.0) / 2600.0, 0.0, 0.8).astype(np.float32)

        # Stateful anti-alias & post-processing filters
        self._decim_sos = butter(4, 10500.0, btype="lowpass", fs=self.IN_SR, output="sos")
        self._decim_zi = np.zeros((self._decim_sos.shape[0], 2), dtype=np.float64)
        self._ups_sos = butter(4, 10500.0, btype="lowpass", fs=self.IN_SR, output="sos")
        self._ups_zi = np.zeros((self._ups_sos.shape[0], 2), dtype=np.float64)

        self._hp_sos = None
        self._hp_zi = None
        self._shelf_sos = _make_high_shelf_sos(self.IN_SR, 3200.0, 0.0)
        self._shelf_zi = np.zeros((self._shelf_sos.shape[0], 2), dtype=np.float64)

        # Streaming ring/FIFO buffers at 24 kHz
        self._in_buf = np.zeros(self.FFT_SIZE, dtype=np.float32)
        self._in_accum = np.empty(0, dtype=np.float32)
        self._ola_buf = np.zeros(self.FFT_SIZE, dtype=np.float32)
        self._out_fifo = np.empty(0, dtype=np.float32)

        # Phase vocoder state
        self._prev_phase = np.zeros(self._n_bins, dtype=np.float32)
        self._sum_phase = np.zeros(self._n_bins, dtype=np.float32)

        # Gate state
        self._gate_gain = 0.0
        self._decim_phase = 0

        self.set_preset(preset)
        if pitch is not None or formant is not None:
            self.set_params(pitch=pitch, formant=formant)

    def _rebuild_eq_locked(self):
        if self.hp_hz >= 25.0:
            self._hp_sos = butter(2, min(self.hp_hz, 800.0), btype="highpass", fs=self.IN_SR, output="sos")
            self._hp_zi = np.zeros((self._hp_sos.shape[0], 2), dtype=np.float64)
        else:
            self._hp_sos = None
            self._hp_zi = None
        self._shelf_sos = _make_high_shelf_sos(self.IN_SR, 3200.0, self.brightness)
        self._shelf_zi = np.zeros((self._shelf_sos.shape[0], 2), dtype=np.float64)

    def _reset_dsp_state_locked(self):
        self._in_buf.fill(0.0)
        self._in_accum = np.empty(0, dtype=np.float32)
        self._ola_buf.fill(0.0)
        self._out_fifo = np.empty(0, dtype=np.float32)
        self._prev_phase.fill(0.0)
        self._sum_phase.fill(0.0)
        self._decim_zi.fill(0.0)
        self._ups_zi.fill(0.0)
        self._gate_gain = 0.0
        self._decim_phase = 0

    def is_bypassed(self) -> bool:
        return (
            self.preset == "off"
            and abs(self.pitch) < 0.05
            and abs(self.formant - 1.0) < 0.01
            and abs(self.brightness) < 0.1
            and self.hp_hz < 25.0
        )

    def set_preset(self, preset_id: str) -> dict:
        if preset_id not in VOICE_PRESETS:
            preset_id = "off"
        p = VOICE_PRESETS[preset_id]
        with self._lock:
            was_bypass = self.is_bypassed()
            self.preset = p["id"]
            self.pitch = float(p["pitch"])
            self.formant = float(p["formant"])
            self.brightness = float(p["brightness"])
            self.hp_hz = float(p["hp_hz"])
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def set_params(self, pitch=None, formant=None, brightness=None, hp_hz=None) -> dict:
        with self._lock:
            was_bypass = self.is_bypassed()
            if pitch is not None:
                self.pitch = max(-12.0, min(12.0, float(pitch)))
                self.preset = "custom"
            if formant is not None:
                self.formant = max(0.70, min(1.50, float(formant)))
                self.preset = "custom"
            if brightness is not None:
                self.brightness = max(-6.0, min(8.0, float(brightness)))
            if hp_hz is not None:
                self.hp_hz = max(0.0, min(400.0, float(hp_hz)))
            if self.preset == "custom" and abs(self.pitch) < 0.05 and abs(self.formant - 1.0) < 0.01:
                self.preset = "off"
                self.brightness = 0.0
                self.hp_hz = 0.0
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def get_state_locked(self) -> dict:
        return {
            "preset": self.preset,
            "pitch": round(self.pitch, 2),
            "formant": round(self.formant, 3),
            "brightness": round(self.brightness, 2),
            "hp_hz": round(self.hp_hz, 1),
        }

    def get_state(self) -> dict:
        with self._lock:
            return self.get_state_locked()

    def _process_hop_locked(self, frame: np.ndarray, pitch_ratio: float, formant_ratio: float) -> np.ndarray:
        windowed = frame * self._win
        spec = np.fft.rfft(windowed, n=self.FFT_SIZE)
        mag = np.abs(spec).astype(np.float32)
        phase = np.angle(spec).astype(np.float32)

        # 1. Cepstral spectral envelope (smooth vocal tract formants)
        log_mag = np.log(mag + 1e-6)
        ceps = np.fft.irfft(log_mag, n=self.FFT_SIZE)
        ceps *= self._lifter
        env = np.exp(np.clip(np.fft.rfft(ceps, n=self.FFT_SIZE).real, -12.0, 12.0)).astype(np.float32)

        # 2. Pitch-neutral excitation magnitude
        exc_mag = mag / (env + 1e-5)

        # 3. Phase Vocoder instantaneous frequency estimation
        dp = phase - self._prev_phase - self._expected_phase_adv
        dp = (dp + np.pi) % (2.0 * np.pi) - np.pi
        true_freq_bin = self._bins + dp * (self.FFT_SIZE / (2.0 * np.pi * self.HOP))
        self._prev_phase = phase

        # 4. Pitch shift excitation magnitude + weighted frequency shift
        new_exc = np.zeros(self._n_bins, dtype=np.float32)
        new_freq = np.zeros(self._n_bins, dtype=np.float32)

        dst_idx = np.rint(self._bins * pitch_ratio).astype(np.int32)
        valid = (dst_idx >= 0) & (dst_idx < self._n_bins)
        d_valid = dst_idx[valid]
        e_valid = exc_mag[valid]
        f_valid = true_freq_bin[valid] * pitch_ratio

        np.add.at(new_exc, d_valid, e_valid)
        # Keep frequency of strongest contributing bin (simple & crisp)
        w_acc = np.zeros(self._n_bins, dtype=np.float32)
        np.add.at(w_acc, d_valid, e_valid)
        np.add.at(new_freq, d_valid, e_valid * f_valid)
        nonzero = w_acc > 1e-8
        new_freq[nonzero] /= w_acc[nonzero]
        empty = ~nonzero
        new_freq[empty] = self._bins[empty]

        # 5. Synthesize continuous phase
        self._sum_phase += (2.0 * np.pi * self.HOP * new_freq / float(self.FFT_SIZE)).astype(np.float32)
        # Wrap periodically to preserve float32 precision
        self._sum_phase = (self._sum_phase + np.pi) % (2.0 * np.pi) - np.pi

        # 6. Independent formant warping on spectral envelope
        src_freqs = self._freqs / formant_ratio
        warped_env = np.interp(src_freqs, self._freqs, env, left=env[0], right=env[-1] * 0.25).astype(np.float32)
        # Blend back original HF sibilance so consonants stay crisp
        final_env = warped_env * (1.0 - self._sib_blend) + env * self._sib_blend

        out_mag = new_exc * final_env
        out_spec = out_mag * np.exp(1j * self._sum_phase)
        out_frame = np.fft.irfft(out_spec, n=self.FFT_SIZE).astype(np.float32) * self._win

        self._ola_buf += out_frame
        hop_out = (self._ola_buf[: self.HOP] / self._ola_norm).copy()
        self._ola_buf[: -self.HOP] = self._ola_buf[self.HOP :]
        self._ola_buf[-self.HOP :] = 0.0
        return hop_out

    def process(self, mono_48k: np.ndarray) -> np.ndarray:
        if mono_48k is None or len(mono_48k) == 0:
            return mono_48k

        with self._lock:
            if self.is_bypassed():
                return mono_48k

            pitch_ratio = float(2.0 ** (self.pitch / 12.0))
            formant_ratio = float(self.formant)
            n_in = len(mono_48k)

            # 1. Anti-alias lowpass + 2x decimate (48 kHz -> 24 kHz)
            filtered_in, self._decim_zi = sosfilt(
                self._decim_sos, mono_48k.astype(np.float64, copy=False), zi=self._decim_zi
            )
            sig_24k = filtered_in[self._decim_phase :: 2].astype(np.float32)
            self._decim_phase = (self._decim_phase + n_in) & 1

            # 2. Accumulate and run STFT hops at 24 kHz
            if len(self._in_accum) == 0:
                self._in_accum = sig_24k
            else:
                self._in_accum = np.concatenate((self._in_accum, sig_24k))

            hop_outputs = []
            pos = 0
            total = len(self._in_accum)
            while total - pos >= self.HOP:
                chunk = self._in_accum[pos : pos + self.HOP]
                pos += self.HOP
                self._in_buf[: -self.HOP] = self._in_buf[self.HOP :]
                self._in_buf[-self.HOP :] = chunk
                hop_outputs.append(self._process_hop_locked(self._in_buf, pitch_ratio, formant_ratio))

            self._in_accum = self._in_accum[pos:]
            if hop_outputs:
                new_out = np.concatenate(hop_outputs)
                self._out_fifo = new_out if len(self._out_fifo) == 0 else np.concatenate((self._out_fifo, new_out))

            need_24k = max(1, (n_in + 1) // 2)
            if len(self._out_fifo) >= need_24k:
                out_24k = self._out_fifo[:need_24k]
                self._out_fifo = self._out_fifo[need_24k:]
            else:
                out_24k = np.zeros(need_24k, dtype=np.float32)
                if len(self._out_fifo) > 0:
                    out_24k[: len(self._out_fifo)] = self._out_fifo
                self._out_fifo = np.empty(0, dtype=np.float32)

            # 3. 2x upsample (24 kHz -> 48 kHz) via zero-stuffing + stateful lowpass
            up = np.zeros(need_24k * 2, dtype=np.float64)
            up[::2] = out_24k * 2.0
            out_48k, self._ups_zi = sosfilt(self._ups_sos, up, zi=self._ups_zi)
            out_48k = out_48k[:n_in]

            # 4. High-pass filter (remove male chest boom)
            if self._hp_sos is not None:
                out_48k, self._hp_zi = sosfilt(self._hp_sos, out_48k, zi=self._hp_zi)

            # 5. Anime brightness high-shelf EQ
            out_48k, self._shelf_zi = sosfilt(self._shelf_sos, out_48k, zi=self._shelf_zi)

            # 6. Smooth RMS noise gate (prevents shifting fan/room hiss)
            in_rms = float(np.sqrt(np.mean(mono_48k * mono_48k)))
            target_gate = 1.0 if in_rms > 0.008 else (in_rms / 0.008) ** 2
            alpha = 0.35 if target_gate > self._gate_gain else 0.12
            g_start = self._gate_gain
            self._gate_gain += alpha * (target_gate - self._gate_gain)
            gate_env = np.linspace(g_start, self._gate_gain, n_in, dtype=np.float64)
            out_48k *= gate_env

            # 7. Soft-knee tanh limiter
            out_48k = 0.98 * np.tanh(out_48k * 1.15)
            return out_48k.astype(np.float32)
