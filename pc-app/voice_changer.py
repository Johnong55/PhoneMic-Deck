import threading
import numpy as np
from scipy.signal import butter, correlate, sosfilt

try:
    import parselmouth
    from parselmouth.praat import call as praat_call
    HAS_PRAAT = True
except ImportError:
    HAS_PRAAT = False

try:
    from rvc_onnx import RvcRealtimeEngine, is_rvc_available, list_rvc_voices
    HAS_RVC = True
except ImportError:
    RvcRealtimeEngine = None
    HAS_RVC = False
    def is_rvc_available():
        return False
    def list_rvc_voices():
        return []

RVC_PRESET_MAP = {
    "vn_girl": ("tsukuyomi", 11.0),
    "vn_soft": ("tokina_shigure", 9.0),
    "banhbeo": ("amitaro", 12.0),
    "anime": ("amitaro", 13.0),
    "deep": ("tokina_shigure", -6.0),
}

PRESET_ORDER = ["off", "vn_girl", "vn_soft", "banhbeo", "anime", "deep"]

VOICE_PRESETS = {
    "off": {
        "id": "off",
        "label": "Giọng Gốc",
        "pitch": 0.0,
        "formant": 1.00,
        "denoise": 0.0,
        "hp_hz": 0.0,
        "scoop_db": 0.0,
        "presence_db": 0.0,
    },
    "vn_girl": {
        "id": "vn_girl",
        "label": "Nữ VN Tự Nhiên",
        "pitch": 5.0,
        "formant": 1.15,
        "denoise": 0.35,
        "hp_hz": 140.0,
        "scoop_db": -1.2,
        "presence_db": 1.0,
    },
    "vn_soft": {
        "id": "vn_soft",
        "label": "Nữ Nhẹ Nhàng",
        "pitch": 4.0,
        "formant": 1.12,
        "denoise": 0.35,
        "hp_hz": 130.0,
        "scoop_db": -1.0,
        "presence_db": 0.8,
    },
    "banhbeo": {
        "id": "banhbeo",
        "label": "Gái Bánh Bèo",
        "pitch": 6.5,
        "formant": 1.18,
        "denoise": 0.35,
        "hp_hz": 150.0,
        "scoop_db": -1.5,
        "presence_db": 1.2,
    },
    "anime": {
        "id": "anime",
        "label": "Anime Nhẹ",
        "pitch": 7.5,
        "formant": 1.20,
        "denoise": 0.35,
        "hp_hz": 160.0,
        "scoop_db": -1.8,
        "presence_db": 1.4,
    },
    "deep": {
        "id": "deep",
        "label": "Quỷ Trầm",
        "pitch": -4.5,
        "formant": 0.86,
        "denoise": 0.30,
        "hp_hz": 65.0,
        "scoop_db": 0.0,
        "presence_db": 0.0,
    },
}


def get_presets_list():
    return [
        {
            "id": VOICE_PRESETS[pid]["id"],
            "label": VOICE_PRESETS[pid]["label"],
            "pitch": VOICE_PRESETS[pid]["pitch"],
            "formant": VOICE_PRESETS[pid]["formant"],
            "denoise": VOICE_PRESETS[pid]["denoise"],
        }
        for pid in PRESET_ORDER
    ]


def _make_peaking_sos(sr: float, fc: float, gain_db: float, q: float = 1.0) -> np.ndarray:
    if abs(gain_db) < 0.05:
        return np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * fc / sr
    cos_w0 = np.cos(w0)
    alpha = np.sin(w0) / (2.0 * q)

    b0 = 1.0 + alpha * a
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


class StreamingDenoiser:
    """
    Lightweight real-time Decision-Directed Wiener spectral denoiser at 24 kHz
    (N=512, hop=128 = 5.33 ms, Hann COLA overlap-add).
    Runs BEFORE F0 detection & voice conversion so fan/room noise is removed gently
    without underwater 'musical noise' artifacts.
    """

    FFT_N = 512
    HOP = 128

    def __init__(self, sr: int = 24000):
        self.sr = sr
        win = np.hanning(self.FFT_N + 1)[:-1].astype(np.float32)
        self._win = win
        # Sum of w^2 spaced by HOP=128 for Hann N=512 is 1.5
        self._ola_norm = float(np.sum((win ** 2)[:: self.HOP]))
        self._n_bins = self.FFT_N // 2 + 1
        self._reset()

    def _reset(self):
        self._in_buf = np.zeros(self.FFT_N, dtype=np.float32)
        self._in_accum = np.empty(0, dtype=np.float32)
        self._ola_buf = np.zeros(self.FFT_N, dtype=np.float32)
        self._out_fifo = np.empty(0, dtype=np.float32)
        self._noise_psd = np.full(self._n_bins, 1e-6, dtype=np.float32)
        self._prev_clean_psd = np.zeros(self._n_bins, dtype=np.float32)
        self._prev_gain = np.ones(self._n_bins, dtype=np.float32)
        self._initialized = False

    def reset(self):
        self._reset()

    def process(self, sig_24k: np.ndarray, strength: float) -> np.ndarray:
        strength = float(max(0.0, min(1.0, strength)))
        if strength < 0.01 or len(sig_24k) == 0:
            return sig_24k

        # Smooth spectral gain floor: -20 dB at strength=1.0
        min_gain = float(10.0 ** (-20.0 * strength / 20.0))
        # Compensate downward minimum-tracker bias on stationary noise PSD
        oversub = 2.0 + 2.5 * strength

        if len(self._in_accum) == 0:
            self._in_accum = sig_24k.astype(np.float32, copy=False)
        else:
            self._in_accum = np.concatenate((self._in_accum, sig_24k.astype(np.float32, copy=False)))

        outs = []
        pos = 0
        total = len(self._in_accum)
        while total - pos >= self.HOP:
            chunk = self._in_accum[pos : pos + self.HOP]
            pos += self.HOP
            self._in_buf[: -self.HOP] = self._in_buf[self.HOP :]
            self._in_buf[-self.HOP :] = chunk

            spec = np.fft.rfft(self._in_buf * self._win, n=self.FFT_N)
            mag = np.abs(spec).astype(np.float32)
            psd = mag * mag

            frame_rms = float(np.sqrt(np.mean(chunk * chunk)))
            if not self._initialized:
                self._noise_psd = np.maximum(psd, 1e-7)
                self._initialized = True
            else:
                # Asymmetric noise-floor tracker: fast down in pauses, very slow up in speech
                down_mask = psd < self._noise_psd
                alpha_up = 0.008 if frame_rms < 0.015 else 0.001
                self._noise_psd = np.where(
                    down_mask,
                    0.85 * self._noise_psd + 0.15 * psd,
                    (1.0 - alpha_up) * self._noise_psd + alpha_up * psd,
                )

            noise_est = np.maximum(self._noise_psd * oversub, 1e-8)
            post_snr = np.maximum(psd / noise_est - 1.0, 0.0)
            # Decision-Directed a priori SNR (suppresses musical noise)
            prior_snr = 0.88 * (self._prev_clean_psd / noise_est) + 0.12 * post_snr
            gain = prior_snr / (1.0 + prior_snr)
            # Smooth gain across time and frequency (3-tap frequency smooth)
            gain = np.clip(gain, min_gain, 1.0)
            gain = 0.72 * self._prev_gain + 0.28 * gain
            if len(gain) > 2:
                g_smooth = gain.copy()
                g_smooth[1:-1] = 0.2 * gain[:-2] + 0.6 * gain[1:-1] + 0.2 * gain[2:]
                gain = g_smooth

            self._prev_gain = gain
            self._prev_clean_psd = (gain * mag) ** 2

            out_frame = np.fft.irfft(spec * gain, n=self.FFT_N).astype(np.float32) * self._win
            self._ola_buf += out_frame
            outs.append((self._ola_buf[: self.HOP] / self._ola_norm).copy())
            self._ola_buf[: -self.HOP] = self._ola_buf[self.HOP :]
            self._ola_buf[-self.HOP :] = 0.0

        self._in_accum = self._in_accum[pos:]
        if outs:
            new_out = np.concatenate(outs)
            self._out_fifo = new_out if len(self._out_fifo) == 0 else np.concatenate((self._out_fifo, new_out))

        n_need = len(sig_24k)
        if len(self._out_fifo) >= n_need:
            res = self._out_fifo[:n_need]
            self._out_fifo = self._out_fifo[n_need:]
        else:
            res = np.zeros(n_need, dtype=np.float32)
            if len(self._out_fifo) > 0:
                res[: len(self._out_fifo)] = self._out_fifo
            self._out_fifo = np.empty(0, dtype=np.float32)
        return res


def extract_yin_f0(
    win_24k: np.ndarray,
    sr: int = 24000,
    frame_len: int = 720,
    step: int = 240,
    fmin: float = 70.0,
    fmax: float = 360.0,
    cmnd_thresh: float = 0.22,
    speaker_f0_ema: float = 0.0,
):
    """
    Vectorized YIN F0 detector with strict Voiced/Unvoiced classification:
      - Unvoiced sounds (s, x, kh, ph, th, bursts, breath) strictly receive f0 = 0.0
      - Octave-jump guard using local median & slow speaker EMA (NO musical quantization!)
      - Very light [0.2, 0.6, 0.2] smoothing ONLY inside contiguous voiced runs >= 3,
        preserving glottal-stop breaks in Vietnamese 'thanh ngã' and 'thanh nặng'.
    Returns (times_sec, f0_hz, voiced_bool, updated_speaker_ema).
    """
    tau_min = max(2, int(sr / fmax))
    tau_max = min(frame_len // 2, int(sr / fmin))
    n_frames = max(0, (len(win_24k) - frame_len) // step + 1)
    if n_frames == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64), np.empty(0, dtype=bool), speaker_f0_ema

    times = np.empty(n_frames, dtype=np.float64)
    f0 = np.zeros(n_frames, dtype=np.float64)
    voiced = np.zeros(n_frames, dtype=bool)
    fft_n = 1 << int(np.ceil(np.log2(frame_len * 2)))
    freqs = np.fft.rfftfreq(frame_len, d=1.0 / sr)
    low_band = freqs < 2500.0

    for i in range(n_frames):
        s0 = i * step
        x = win_24k[s0 : s0 + frame_len].astype(np.float64, copy=False)
        times[i] = (s0 + 0.5 * frame_len) / float(sr)

        rms = float(np.sqrt(np.mean(x * x)))
        if rms < 0.004:
            continue

        # Fast unvoiced fricative / breath guard (ZCR + low-band energy ratio)
        zcr = float(np.mean((x[:-1] * x[1:]) < 0.0))
        if zcr > 0.14:
            continue

        mag2 = np.abs(np.fft.rfft(x * np.hanning(frame_len))) ** 2
        total_e = float(np.sum(mag2)) + 1e-12
        low_ratio = float(np.sum(mag2[low_band]) / total_e)
        if low_ratio < 0.45:
            continue

        # Difference function via FFT autocorrelation
        X = np.fft.rfft(x, n=fft_n)
        acf = np.fft.irfft(X * np.conj(X), n=fft_n)[: tau_max + 2]
        x2 = x * x
        csum = np.concatenate(([0.0], np.cumsum(x2)))
        e0 = csum[frame_len] - csum[0]
        taus = np.arange(0, tau_max + 2)
        d = np.empty(tau_max + 2, dtype=np.float64)
        d[0] = 0.0
        # Energy over [0..W-tau] + [tau..W] approximated cleanly with half-window for YIN stability
        # Use exact lag-dependent energy sum
        t_idx = taus[1:]
        e_left = csum[frame_len - t_idx]
        e_right = csum[frame_len] - csum[t_idx]
        d[1:] = np.maximum(0.0, e_left + e_right - 2.0 * acf[1:])

        # Cumulative Mean Normalized Difference Function (CMNDF)
        cmnd = np.ones(tau_max + 2, dtype=np.float64)
        cum_d = np.cumsum(d[1:])
        cmnd[1:] = d[1:] * t_idx / np.maximum(cum_d, 1e-12)

        search = cmnd[tau_min : tau_max + 1]
        if len(search) == 0:
            continue

        # Pick first local dip below cmnd_thresh (YIN absolute threshold rule)
        below = np.where(search < cmnd_thresh)[0]
        if len(below) > 0:
            idx = int(below[0])
            while idx + 1 < len(search) and search[idx + 1] < search[idx]:
                idx += 1
            tau = tau_min + idx
            d_min = float(cmnd[tau])
        else:
            continue

        # Parabolic interpolation around dip minimum
        if 1 <= tau <= tau_max:
            y0, y1, y2 = cmnd[tau - 1], cmnd[tau], cmnd[tau + 1]
            denom = 2.0 * (2.0 * y1 - y2 - y0)
            delta = (y0 - y2) / denom if abs(denom) > 1e-12 else 0.0
            delta = max(-0.5, min(0.5, delta))
            tau_refined = tau + delta
        else:
            tau_refined = float(tau)

        if d_min < cmnd_thresh and tau_refined > 0.0:
            cand_f0 = sr / tau_refined
            if fmin <= cand_f0 <= fmax:
                f0[i] = cand_f0
                voiced[i] = True

    # Octave-jump guard anchored by local voiced median & slow speaker EMA
    v_vals = f0[voiced]
    if len(v_vals) > 0:
        local_med = float(np.median(v_vals))
        anchor = speaker_f0_ema if speaker_f0_ema > 0.0 else local_med
        for i in range(n_frames):
            if not voiced[i]:
                continue
            val = f0[i]
            ratio = val / max(anchor, 1e-6)
            if ratio > 1.75 and fmin <= val * 0.5 <= fmax:
                if abs(val * 0.5 - anchor) < abs(val - anchor):
                    f0[i] = val * 0.5
            elif ratio < 0.58 and fmin <= val * 2.0 <= fmax:
                if abs(val * 2.0 - anchor) < abs(val - anchor):
                    f0[i] = val * 2.0

        # Update slow speaker F0 EMA
        clean_med = float(np.median(f0[voiced]))
        if speaker_f0_ema <= 0.0:
            speaker_f0_ema = clean_med
        else:
            speaker_f0_ema = 0.90 * speaker_f0_ema + 0.10 * clean_med

    # Very light [0.2, 0.6, 0.2] smoothing ONLY inside contiguous voiced runs >= 3
    # NEVER fills or bridges across unvoiced glottal-stop breaks ('thanh ngã', 'thanh nặng').
    smoothed = f0.copy()
    i = 0
    while i < n_frames:
        if not voiced[i]:
            i += 1
            continue
        j = i
        while j < n_frames and voiced[j]:
            j += 1
        if j - i >= 3:
            for k in range(i + 1, j - 1):
                smoothed[k] = 0.2 * f0[k - 1] + 0.6 * f0[k] + 0.2 * f0[k + 1]
        i = j

    return times, smoothed, voiced, speaker_f0_ema


class RealtimeVoiceChanger:
    """
    Vietnamese-safe Natural Female Voice Changer (v2.5.0):
      1. Light streaming input denoiser BEFORE voice conversion (removes fan/room noise)
      2. Vectorized YIN F0 detector with strict V/UV gating, octave-jump guard, and
         light contiguous-run smoothing preserving all 6 Vietnamese tones (incl. ngã/nặng)
      3. Constant-ratio pitch shift (+5 st default, +3..+8) & independent formant (1.15, 1.10..1.20)
         via Praat TD-PSOLA applied ONLY to voiced frames; unvoiced (s, x, kh, ph, th) & breath
         pass through clean without pitch forcing!
      4. WSOLA cross-correlation phase alignment (240 ms win, 75 ms hop, 30 ms xfade)
      5. Soft hysteresis noise gate (-26 dB floor), subtle natural EQ, soft-knee limiter (> 0.85)
    """

    IN_SR = 48000
    PROC_SR = 24000
    WIN = 5760          # 240 ms at 24 kHz
    HOP = 1800          # 75 ms at 24 kHz
    XFADE = 720         # 30 ms at 24 kHz
    MAX_LAG = 144       # ±6 ms WSOLA alignment search
    CENTER_START = 1620 # 67.5 ms into window

    def __init__(
        self,
        preset: str = "off",
        pitch: float = None,
        formant: float = None,
        denoise: float = None,
        engine_mode: str = "rvc",
        rvc_voice: str = "tsukuyomi",
        rvc_pitch: float = 11.0,
        rvc_block_ms: int = 220,
        rvc_f0: str = "yin",
    ):
        self._lock = threading.Lock()

        self.preset = "off"
        self.pitch = 0.0
        self.formant = 1.0
        self.denoise = 0.0
        self.hp_hz = 0.0
        self.scoop_db = 0.0
        self.presence_db = 0.0

        self.engine_mode = "rvc" if (engine_mode == "rvc" and is_rvc_available()) else "dsp"
        self.rvc_voice = str(rvc_voice or "tsukuyomi")
        self.rvc_pitch = float(11.0 if rvc_pitch is None else rvc_pitch)
        self.rvc_block_ms = int(220 if rvc_block_ms is None else rvc_block_ms)
        self.rvc_f0 = "rmvpe" if str(rvc_f0 or "yin").lower() == "rmvpe" else "yin"
        self._rvc = (
            RvcRealtimeEngine(
                voice_id=self.rvc_voice,
                pitch=self.rvc_pitch,
                block_ms=self.rvc_block_ms,
                f0_method=self.rvc_f0,
            )
            if (HAS_RVC and is_rvc_available())
            else None
        )

        t = (np.arange(self.XFADE, dtype=np.float32) + 0.5) / float(self.XFADE)
        self._fade_in = (0.5 * (1.0 - np.cos(np.pi * t))).astype(np.float32)
        self._fade_out = (1.0 - self._fade_in).astype(np.float32)

        # 8 ms Hann smoothing kernel for V/UV mask blending
        mk_len = 192
        self._vuv_kernel = np.hanning(mk_len).astype(np.float32)
        self._vuv_kernel /= np.sum(self._vuv_kernel)

        self._decim_sos = butter(4, 10500.0, btype="lowpass", fs=self.IN_SR, output="sos")
        self._decim_zi = np.zeros((self._decim_sos.shape[0], 2), dtype=np.float64)
        self._ups_sos = butter(4, 10500.0, btype="lowpass", fs=self.IN_SR, output="sos")
        self._ups_zi = np.zeros((self._ups_sos.shape[0], 2), dtype=np.float64)
        self._rumble_sos = butter(2, 80.0, btype="highpass", fs=self.PROC_SR, output="sos")
        self._rumble_zi = np.zeros((self._rumble_sos.shape[0], 2), dtype=np.float64)

        self._denoiser = StreamingDenoiser(sr=self.PROC_SR)
        self._eq_sos = None
        self._eq_zi = None

        self._in_buf = np.zeros(self.WIN, dtype=np.float32)
        self._in_accum = np.empty(0, dtype=np.float32)
        self._prev_tail = np.zeros(self.XFADE, dtype=np.float32)
        self._out_fifo = np.empty(0, dtype=np.float32)

        # Speaker F0 EMA (for octave-jump continuity)
        self._speaker_f0_ema = 0.0

        # Soft hysteresis noise gate state (-26 dB floor = 0.05)
        self._gate_floor = 0.05
        self._gate_open = False
        self._gate_gain = 1.0
        self._decim_phase = 0

        self.set_preset(preset)
        if pitch is not None or formant is not None or denoise is not None:
            self.set_params(pitch=pitch, formant=formant, denoise=denoise)

    def _rebuild_eq_locked(self):
        sections = []
        if self.hp_hz >= 25.0:
            sections.append(butter(2, min(self.hp_hz, 800.0), btype="highpass", fs=self.IN_SR, output="sos"))
        if abs(self.scoop_db) >= 0.05:
            sections.append(_make_peaking_sos(self.IN_SR, 380.0, self.scoop_db, q=1.1))
        if abs(self.presence_db) >= 0.05:
            sections.append(_make_peaking_sos(self.IN_SR, 3000.0, self.presence_db, q=1.0))
        # Clean 9.0 kHz anti-buzz low-pass preserves crisp s/x while blocking digital hiss
        sections.append(butter(2, 9000.0, btype="lowpass", fs=self.IN_SR, output="sos"))

        self._eq_sos = np.vstack(sections)
        self._eq_zi = np.zeros((self._eq_sos.shape[0], 2), dtype=np.float64)

    def _reset_dsp_state_locked(self):
        self._in_buf.fill(0.0)
        self._in_accum = np.empty(0, dtype=np.float32)
        self._prev_tail.fill(0.0)
        self._out_fifo = np.empty(0, dtype=np.float32)
        self._decim_zi.fill(0.0)
        self._ups_zi.fill(0.0)
        self._rumble_zi.fill(0.0)
        self._denoiser.reset()
        if self._eq_zi is not None:
            self._eq_zi.fill(0.0)
        self._speaker_f0_ema = 0.0
        self._gate_open = False
        self._gate_gain = 1.0
        self._decim_phase = 0

    def is_bypassed(self) -> bool:
        if self.engine_mode == "rvc" and self._rvc is not None:
            return self.preset == "off"
        return (
            self.preset == "off"
            and abs(self.pitch) < 0.05
            and abs(self.formant - 1.0) < 0.01
            and self.denoise < 0.01
        )

    def set_engine_mode(self, mode: str) -> dict:
        m = str(mode or "dsp").lower()
        with self._lock:
            if m == "rvc" and self._rvc is not None and is_rvc_available():
                self.engine_mode = "rvc"
                self._rvc.reset_stream()
                if self.preset != "off":
                    self._rvc.set_config(voice_id=self.rvc_voice, pitch=self.rvc_pitch, block_ms=self.rvc_block_ms)
            else:
                self.engine_mode = "dsp"
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def set_rvc_params(self, voice_id=None, pitch=None, block_ms=None, f0_method=None) -> dict:
        with self._lock:
            if voice_id is not None:
                self.rvc_voice = str(voice_id)
                if self.preset == "off":
                    self.preset = "custom"
            if pitch is not None:
                self.rvc_pitch = max(-16.0, min(16.0, float(pitch)))
            if block_ms is not None:
                self.rvc_block_ms = max(140, min(260, int(block_ms)))
            if f0_method is not None:
                self.rvc_f0 = "rmvpe" if str(f0_method).lower() == "rmvpe" else "yin"
            if self._rvc is not None:
                self._rvc.set_config(
                    voice_id=self.rvc_voice if voice_id is not None else None,
                    pitch=self.rvc_pitch if pitch is not None else None,
                    block_ms=self.rvc_block_ms if block_ms is not None else None,
                    f0_method=self.rvc_f0 if f0_method is not None else None,
                )
            return self.get_state_locked()

    def preload_rvc_if_active(self):
        if self.engine_mode == "rvc" and self._rvc is not None and not self._rvc.is_ready():
            threading.Thread(target=self._rvc.ensure_loaded, args=(self.rvc_voice,), daemon=True).start()

    def set_preset(self, preset_id: str) -> dict:
        if preset_id not in VOICE_PRESETS:
            preset_id = "off"
        p = VOICE_PRESETS[preset_id]
        rvc_update = None
        with self._lock:
            was_bypass = self.is_bypassed()
            self.preset = p["id"]
            self.pitch = float(p["pitch"])
            self.formant = float(p["formant"])
            self.denoise = float(p["denoise"])
            self.hp_hz = float(p["hp_hz"])
            self.scoop_db = float(p["scoop_db"])
            self.presence_db = float(p["presence_db"])
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
                if self._rvc is not None:
                    self._rvc.reset_stream()
            if self.engine_mode == "rvc" and preset_id in RVC_PRESET_MAP and self._rvc is not None:
                vid, r_pitch = RVC_PRESET_MAP[preset_id]
                self.rvc_voice = vid
                self.rvc_pitch = float(r_pitch)
                rvc_update = (vid, float(r_pitch))
            st = self.get_state_locked()
        if rvc_update is not None and self._rvc is not None:
            self._rvc.set_config(voice_id=rvc_update[0], pitch=rvc_update[1])
        return st

    def set_params(self, pitch=None, formant=None, denoise=None) -> dict:
        with self._lock:
            was_bypass = self.is_bypassed()
            if self.preset == "off" and (pitch is not None or formant is not None):
                self.hp_hz = 140.0
                self.scoop_db = -1.2
                self.presence_db = 1.0
            if pitch is not None:
                self.pitch = max(-12.0, min(12.0, float(pitch)))
                self.preset = "custom"
            if formant is not None:
                self.formant = max(0.75, min(1.40, float(formant)))
                self.preset = "custom"
            if denoise is not None:
                self.denoise = max(0.0, min(1.0, float(denoise)))
            if self.preset == "custom" and abs(self.pitch) < 0.05 and abs(self.formant - 1.0) < 0.01:
                self.preset = "off"
                self.hp_hz = 0.0
                self.scoop_db = 0.0
                self.presence_db = 0.0
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def get_state_locked(self) -> dict:
        rvc_avail = is_rvc_available()
        rvc_voices_ui = [
            {"id": v["id"], "label": v["label"], "default_pitch": v["default_pitch"]}
            for v in list_rvc_voices()
        ]
        return {
            "preset": self.preset,
            "pitch": round(self.pitch, 2),
            "formant": round(self.formant, 3),
            "denoise": round(self.denoise, 2),
            "engine": "rvc-onnx-dml" if (self.engine_mode == "rvc" and self._rvc is not None) else ("yin-praat-psola-rn" if HAS_PRAAT else "bypass"),
            "engine_mode": self.engine_mode,
            "rvc_available": rvc_avail,
            "rvc_ready": bool(self._rvc is not None and self._rvc.is_ready()),
            "rvc_provider": self._rvc.get_provider() if self._rvc is not None else "unavailable",
            "rvc_voice": self.rvc_voice,
            "rvc_voices": rvc_voices_ui,
            "rvc_pitch": round(self.rvc_pitch, 1),
            "rvc_block_ms": int(self.rvc_block_ms),
            "rvc_f0": self.rvc_f0,
            "rvc_infer_ms": self._rvc.get_infer_ms() if self._rvc is not None else 0.0,
        }

    def get_state(self) -> dict:
        with self._lock:
            return self.get_state_locked()

    def _align_wsola_start(self, vals: np.ndarray) -> int:
        default_start = self.CENTER_START
        seg_len = self.HOP + self.XFADE
        prev_energy = float(np.dot(self._prev_tail, self._prev_tail))
        if prev_energy < 1e-6:
            return default_start

        search_lo = max(0, default_start - self.MAX_LAG)
        search_hi = min(len(vals) - seg_len, default_start + self.MAX_LAG)
        if search_hi <= search_lo:
            return default_start

        region = vals[search_lo : search_hi + self.XFADE]
        corr = correlate(region, self._prev_tail, mode="valid", method="auto")
        if len(corr) == 0:
            return default_start
        return search_lo + int(np.argmax(corr))

    def _build_vuv_mask(self, n_samples: int, times: np.ndarray, voiced: np.ndarray, step: int = 240) -> np.ndarray:
        mask = np.zeros(n_samples, dtype=np.float32)
        half = step // 2
        for i, is_v in enumerate(voiced):
            if is_v:
                c = int(round(times[i] * self.PROC_SR))
                lo = max(0, c - half)
                hi = min(n_samples, c + half)
                mask[lo:hi] = 1.0
        # 8 ms smooth crossfade at V/UV boundaries
        return np.convolve(mask, self._vuv_kernel, mode="same").astype(np.float32)

    def _process_hop_locked(self, win_24k: np.ndarray, pitch_mult: float, formant_ratio: float) -> np.ndarray:
        seg_len = self.HOP + self.XFADE
        win_rms = float(np.sqrt(np.mean(win_24k * win_24k)))
        if win_rms < 0.002 or not HAS_PRAAT or (abs(self.pitch) < 0.05 and abs(formant_ratio - 1.0) < 0.01):
            seg = win_24k[self.CENTER_START : self.CENTER_START + seg_len].copy()
        else:
            times, f0_arr, voiced, self._speaker_f0_ema = extract_yin_f0(
                win_24k,
                sr=self.PROC_SR,
                frame_len=720,
                step=240,
                fmin=70.0,
                fmax=360.0,
                cmnd_thresh=0.22,
                speaker_f0_ema=self._speaker_f0_ema,
            )
            n_voiced = int(np.sum(voiced))
            if n_voiced == 0:
                # Purely unvoiced (s, x, kh, ph, th) or breath: keep clean original!
                seg = win_24k[self.CENTER_START : self.CENTER_START + seg_len].copy()
            else:
                try:
                    snd = parselmouth.Sound(win_24k.astype(np.float64), sampling_frequency=float(self.PROC_SR))
                    if abs(formant_ratio - 1.0) >= 0.005:
                        praat_call(snd, "Override sampling frequency", float(self.PROC_SR) * formant_ratio)
                        snd_rs = praat_call(snd, "Resample", float(self.PROC_SR), 16)
                    else:
                        snd_rs = snd

                    manip = praat_call(
                        snd_rs, "To Manipulation", 0.01, 70.0 * formant_ratio, 480.0 * formant_ratio
                    )
                    # Build fresh PitchTier strictly from our YIN voiced frames (constant ratio, zero quantization!)
                    # Note: PitchTier stores absolute target Hz, so multiply by pitch_mult directly (NOT / formant_ratio).
                    pt = praat_call("Create PitchTier", "yin", snd_rs.xmin, snd_rs.xmax)
                    for t_sec, f0_val, is_v in zip(times, f0_arr, voiced):
                        if is_v and f0_val > 0.0:
                            t_rs = t_sec / formant_ratio
                            if snd_rs.xmin <= t_rs <= snd_rs.xmax:
                                target_hz = max(65.0, min(550.0, f0_val * pitch_mult))
                                praat_call(pt, "Add point", float(t_rs), float(target_hz))

                    praat_call([manip, pt], "Replace pitch tier")
                    if abs(formant_ratio - 1.0) >= 0.005:
                        dt = praat_call(manip, "Extract duration tier")
                        praat_call(dt, "Add point", 0.5 * (snd_rs.xmin + snd_rs.xmax), float(formant_ratio))
                        praat_call([manip, dt], "Replace duration tier")

                    out_snd = praat_call(manip, "Get resynthesis (overlap-add)")
                    voiced_vals = out_snd.values[0].astype(np.float32, copy=False)
                    # Match length safely
                    if len(voiced_vals) < self.WIN:
                        padded = win_24k.copy()
                        padded[: len(voiced_vals)] = voiced_vals
                        voiced_vals = padded
                    else:
                        voiced_vals = voiced_vals[: self.WIN]

                    # Blend voiced-resynthesized signal with clean unvoiced original via smooth V/UV mask
                    vuv_mask = self._build_vuv_mask(self.WIN, times, voiced, step=240)
                    vals = vuv_mask * voiced_vals + (1.0 - vuv_mask) * win_24k

                    start = self._align_wsola_start(vals)
                    end = start + seg_len
                    seg = vals[start:end].copy() if len(vals) >= end else win_24k[self.CENTER_START : self.CENTER_START + seg_len].copy()
                except Exception:
                    seg = win_24k[self.CENTER_START : self.CENTER_START + seg_len].copy()

        blended = self._prev_tail * self._fade_out + seg[: self.XFADE] * self._fade_in
        mid = seg[self.XFADE : self.HOP]
        self._prev_tail = seg[self.HOP :].copy()
        return np.concatenate((blended, mid))

    def process(self, mono_48k: np.ndarray) -> np.ndarray:
        if mono_48k is None or len(mono_48k) == 0:
            return mono_48k

        with self._lock:
            if self.is_bypassed():
                return mono_48k
            if self.engine_mode == "rvc" and self._rvc is not None:
                use_rvc = True
                denoise_val = float(self.denoise)
                n_in = len(mono_48k)
                if denoise_val >= 0.05:
                    filtered_in, self._decim_zi = sosfilt(
                        self._decim_sos, mono_48k.astype(np.float64, copy=False), zi=self._decim_zi
                    )
                    sig_24k = filtered_in[self._decim_phase :: 2].astype(np.float32)
                    self._decim_phase = (self._decim_phase + n_in) & 1
                    sig_24k, self._rumble_zi = sosfilt(self._rumble_sos, sig_24k, zi=self._rumble_zi)
                    sig_24k = self._denoiser.process(sig_24k.astype(np.float32, copy=False), denoise_val)
                    up = np.zeros(len(sig_24k) * 2, dtype=np.float64)
                    up[::2] = sig_24k * 2.0
                    clean_48k, self._ups_zi = sosfilt(self._ups_sos, up, zi=self._ups_zi)
                    rvc_in = clean_48k[:n_in].astype(np.float32)
                else:
                    rvc_in = mono_48k.astype(np.float32, copy=False)
            else:
                use_rvc = False

        if use_rvc:
            return self._rvc.process_streaming(rvc_in)

        with self._lock:
            if self.is_bypassed():
                return mono_48k

            pitch_mult = float(2.0 ** (self.pitch / 12.0))
            formant_ratio = float(self.formant)
            n_in = len(mono_48k)

            # 1. Anti-alias lowpass + 2x decimate (48 kHz -> 24 kHz)
            filtered_in, self._decim_zi = sosfilt(
                self._decim_sos, mono_48k.astype(np.float64, copy=False), zi=self._decim_zi
            )
            sig_24k = filtered_in[self._decim_phase :: 2].astype(np.float32)
            self._decim_phase = (self._decim_phase + n_in) & 1

            # 2. 80 Hz rumble HP + light streaming Wiener denoiser BEFORE F0/VC
            sig_24k, self._rumble_zi = sosfilt(self._rumble_sos, sig_24k, zi=self._rumble_zi)
            sig_24k = self._denoiser.process(sig_24k.astype(np.float32, copy=False), self.denoise)

            # 3. Accumulate into HOP chunks and run YIN + voiced-only Praat TD-PSOLA + WSOLA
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
                hop_outputs.append(
                    self._process_hop_locked(self._in_buf, pitch_mult, formant_ratio)
                )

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

            # 4. 2x upsample (24 kHz -> 48 kHz)
            up = np.zeros(need_24k * 2, dtype=np.float64)
            up[::2] = out_24k * 2.0
            out_48k, self._ups_zi = sosfilt(self._ups_sos, up, zi=self._ups_zi)
            out_48k = out_48k[:n_in]

            # 5. Subtle natural female EQ + 9.0 kHz anti-buzz low-pass
            if self._eq_sos is not None:
                out_48k, self._eq_zi = sosfilt(self._eq_sos, out_48k, zi=self._eq_zi)

            # 6. Soft hysteresis noise gate (-26 dB floor so word endings never chop)
            in_rms = float(np.sqrt(np.mean(mono_48k * mono_48k)))
            if self._gate_open:
                if in_rms < 0.005:
                    self._gate_open = False
            else:
                if in_rms > 0.010:
                    self._gate_open = True
            target_gate = 1.0 if self._gate_open else self._gate_floor
            alpha = 0.35 if target_gate > self._gate_gain else 0.05
            g_start = self._gate_gain
            self._gate_gain += alpha * (target_gate - self._gate_gain)
            out_48k *= np.linspace(g_start, self._gate_gain, n_in, dtype=np.float64)

            # 7. Transparent soft-knee limiter (unity below 0.85, hard cap <= 0.98)
            ax = np.abs(out_48k)
            out_48k = np.where(
                ax <= 0.85,
                out_48k,
                np.sign(out_48k) * (0.85 + 0.13 * np.tanh((ax - 0.85) / 0.13)),
            )
            return out_48k.astype(np.float32)

    def process_offline(self, mono_48k: np.ndarray) -> np.ndarray:
        """Process a complete recording cleanly (exact 1:1 length) for A/B Before/After comparison."""
        st = self.get_state()
        if st["preset"] == "off" and st["engine_mode"] == "rvc":
            return mono_48k.astype(np.float32, copy=True)

        if st["engine_mode"] == "rvc" and self._rvc is not None:
            return self._rvc.process_offline(mono_48k.astype(np.float32, copy=False), pitch_override=st["rvc_pitch"])

        inst = RealtimeVoiceChanger(
            preset=st["preset"] if st["preset"] != "custom" else "vn_girl",
            pitch=st["pitch"],
            formant=st["formant"],
            denoise=st["denoise"],
            engine_mode="dsp",
        )
        if inst.is_bypassed():
            return mono_48k.astype(np.float32, copy=True)

        # Pad trailing silence to flush internal pipeline latency cleanly
        pad_len = int(0.32 * self.IN_SR)
        padded = np.concatenate((mono_48k.astype(np.float32, copy=False), np.zeros(pad_len, dtype=np.float32)))
        chunk = 480
        chunks = [inst.process(padded[i : i + chunk]) for i in range(0, len(padded), chunk)]
        full = np.concatenate(chunks)
        # Approximate total algorithmic delay (~210 ms) to align A/B timing nicely
        delay = int(0.21 * self.IN_SR)
        if len(full) >= delay + len(mono_48k):
            return full[delay : delay + len(mono_48k)]
        out = np.zeros(len(mono_48k), dtype=np.float32)
        trimmed = full[min(delay, len(full)) :]
        out[: min(len(trimmed), len(out))] = trimmed[: min(len(trimmed), len(out))]
        return out
