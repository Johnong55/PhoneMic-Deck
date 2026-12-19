import threading
import numpy as np
from scipy.signal import butter, correlate, sosfilt

try:
    import parselmouth
    from parselmouth.praat import call as praat_call
    HAS_PRAAT = True
except ImportError:
    HAS_PRAAT = False

PRESET_ORDER = ["off", "banhbeo", "vn_girl", "anime", "chibi", "deep"]

VOICE_PRESETS = {
    "off": {
        "id": "off",
        "label": "Giọng Gốc",
        "pitch_hz": 0.0,
        "pitch": 0.0,
        "formant": 1.0,
        "pitch_range": 1.0,
        "hp_hz": 0.0,
        "scoop_db": 0.0,
        "presence_db": 0.0,
        "air_db": 0.0,
    },
    "banhbeo": {
        "id": "banhbeo",
        "label": "Gái Bánh Bèo",
        "pitch_hz": 250.0,
        "pitch": 0.0,
        "formant": 1.27,
        "pitch_range": 1.32,
        "hp_hz": 185.0,
        "scoop_db": -3.0,
        "presence_db": 1.6,
        "air_db": 2.2,
    },
    "vn_girl": {
        "id": "vn_girl",
        "label": "Gái VN Tự Nhiên",
        "pitch_hz": 228.0,
        "pitch": 0.0,
        "formant": 1.22,
        "pitch_range": 1.18,
        "hp_hz": 170.0,
        "scoop_db": -2.5,
        "presence_db": 1.2,
        "air_db": 1.5,
    },
    "anime": {
        "id": "anime",
        "label": "Anime Cute",
        "pitch_hz": 278.0,
        "pitch": 0.0,
        "formant": 1.33,
        "pitch_range": 1.35,
        "hp_hz": 200.0,
        "scoop_db": -3.0,
        "presence_db": 1.8,
        "air_db": 2.5,
    },
    "chibi": {
        "id": "chibi",
        "label": "Loli / Chibi",
        "pitch_hz": 315.0,
        "pitch": 0.0,
        "formant": 1.40,
        "pitch_range": 1.40,
        "hp_hz": 215.0,
        "scoop_db": -3.5,
        "presence_db": 1.8,
        "air_db": 2.5,
    },
    "deep": {
        "id": "deep",
        "label": "Quỷ Trầm",
        "pitch_hz": 78.0,
        "pitch": 0.0,
        "formant": 0.82,
        "pitch_range": 0.85,
        "hp_hz": 65.0,
        "scoop_db": 0.0,
        "presence_db": 0.0,
        "air_db": -2.0,
    },
}


def get_presets_list():
    return [
        {
            "id": VOICE_PRESETS[pid]["id"],
            "label": VOICE_PRESETS[pid]["label"],
            "pitch_hz": VOICE_PRESETS[pid]["pitch_hz"],
            "pitch": VOICE_PRESETS[pid]["pitch"],
            "formant": VOICE_PRESETS[pid]["formant"],
            "pitch_range": VOICE_PRESETS[pid]["pitch_range"],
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


def _make_high_shelf_sos(sr: float, fc: float, gain_db: float, q: float = 0.707) -> np.ndarray:
    if abs(gain_db) < 0.05:
        return np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * fc / sr
    cos_w0 = np.cos(w0)
    alpha = np.sin(w0) / (2.0 * q)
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
    Streaming Male -> Vietnamese Female / Bánh Bèo / Anime Voice Changer powered by
    Praat TD-PSOLA ('Change gender') + WSOLA cross-correlation phase alignment:
      - 2x anti-alias decimation (48 kHz -> 24 kHz)
      - 200 ms sliding window, 50 ms hop, 20 ms raised-cosine crossfade
      - WSOLA phase alignment (±5 ms search) eliminates 20 Hz hop-boundary flutter
      - Hysteresis RMS noise gate eliminates chattering/buzz between words
      - Clean female EQ + 9.2 kHz anti-hiss LP + transparent soft-knee limiter (> 0.85)
    """

    IN_SR = 48000
    PROC_SR = 24000
    WIN = 4800          # 200 ms at 24 kHz
    HOP = 1200          # 50 ms at 24 kHz
    XFADE = 480         # 20 ms at 24 kHz
    MAX_LAG = 120       # ±5 ms WSOLA alignment search
    CENTER_START = 1560 # 65 ms into window

    def __init__(self, preset: str = "off", pitch: float = None, formant: float = None):
        self._lock = threading.Lock()

        self.preset = "off"
        self.base_pitch_hz = 0.0
        self.pitch = 0.0
        self.formant = 1.0
        self.pitch_range = 1.0
        self.hp_hz = 0.0
        self.scoop_db = 0.0
        self.presence_db = 0.0
        self.air_db = 0.0

        t = (np.arange(self.XFADE, dtype=np.float32) + 0.5) / float(self.XFADE)
        self._fade_in = (0.5 * (1.0 - np.cos(np.pi * t))).astype(np.float32)
        self._fade_out = (1.0 - self._fade_in).astype(np.float32)

        self._decim_sos = butter(4, 10500.0, btype="lowpass", fs=self.IN_SR, output="sos")
        self._decim_zi = np.zeros((self._decim_sos.shape[0], 2), dtype=np.float64)
        self._ups_sos = butter(4, 10500.0, btype="lowpass", fs=self.IN_SR, output="sos")
        self._ups_zi = np.zeros((self._ups_sos.shape[0], 2), dtype=np.float64)

        self._eq_sos = None
        self._eq_zi = None

        self._in_buf = np.zeros(self.WIN, dtype=np.float32)
        self._in_accum = np.empty(0, dtype=np.float32)
        self._prev_tail = np.zeros(self.XFADE, dtype=np.float32)
        self._out_fifo = np.empty(0, dtype=np.float32)

        # Hysteresis noise gate state
        self._gate_open = False
        self._gate_gain = 0.0
        self._decim_phase = 0

        self.set_preset(preset)
        if pitch is not None or formant is not None:
            self.set_params(pitch=pitch, formant=formant)

    def _rebuild_eq_locked(self):
        sections = []
        if self.hp_hz >= 25.0:
            sections.append(butter(2, min(self.hp_hz, 800.0), btype="highpass", fs=self.IN_SR, output="sos"))
        if abs(self.scoop_db) >= 0.05:
            sections.append(_make_peaking_sos(self.IN_SR, 420.0, self.scoop_db, q=1.2))
        if abs(self.presence_db) >= 0.05:
            sections.append(_make_peaking_sos(self.IN_SR, 2800.0, self.presence_db, q=1.0))
        if abs(self.air_db) >= 0.05:
            sections.append(_make_high_shelf_sos(self.IN_SR, 5200.0, self.air_db, q=0.707))
        # Gentle 9.2 kHz low-pass anti-hiss filter removes high-frequency static/buzz
        sections.append(butter(2, 9200.0, btype="lowpass", fs=self.IN_SR, output="sos"))

        self._eq_sos = np.vstack(sections)
        self._eq_zi = np.zeros((self._eq_sos.shape[0], 2), dtype=np.float64)

    def _reset_dsp_state_locked(self):
        self._in_buf.fill(0.0)
        self._in_accum = np.empty(0, dtype=np.float32)
        self._prev_tail.fill(0.0)
        self._out_fifo = np.empty(0, dtype=np.float32)
        self._decim_zi.fill(0.0)
        self._ups_zi.fill(0.0)
        if self._eq_zi is not None:
            self._eq_zi.fill(0.0)
        self._gate_open = False
        self._gate_gain = 0.0
        self._decim_phase = 0

    def is_bypassed(self) -> bool:
        return (
            self.preset == "off"
            and self.base_pitch_hz <= 0.0
            and abs(self.pitch) < 0.05
            and abs(self.formant - 1.0) < 0.01
        )

    def effective_pitch_hz_locked(self) -> float:
        base = self.base_pitch_hz if self.base_pitch_hz > 0.0 else 130.0
        eff = base * (2.0 ** (self.pitch / 12.0))
        return float(max(65.0, min(460.0, eff)))

    def set_preset(self, preset_id: str) -> dict:
        if preset_id not in VOICE_PRESETS:
            preset_id = "off"
        p = VOICE_PRESETS[preset_id]
        with self._lock:
            was_bypass = self.is_bypassed()
            self.preset = p["id"]
            self.base_pitch_hz = float(p["pitch_hz"])
            self.pitch = float(p["pitch"])
            self.formant = float(p["formant"])
            self.pitch_range = float(p["pitch_range"])
            self.hp_hz = float(p["hp_hz"])
            self.scoop_db = float(p["scoop_db"])
            self.presence_db = float(p["presence_db"])
            self.air_db = float(p["air_db"])
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def set_params(self, pitch=None, formant=None, pitch_range=None) -> dict:
        with self._lock:
            was_bypass = self.is_bypassed()
            if self.preset == "off" and (pitch is not None or formant is not None):
                self.base_pitch_hz = 228.0
                self.pitch_range = 1.2
                self.hp_hz = 170.0
                self.scoop_db = -2.5
                self.presence_db = 1.2
                self.air_db = 1.5
            if pitch is not None:
                self.pitch = max(-12.0, min(12.0, float(pitch)))
                self.preset = "custom"
            if formant is not None:
                self.formant = max(0.70, min(1.50, float(formant)))
                self.preset = "custom"
            if pitch_range is not None:
                self.pitch_range = max(0.5, min(2.0, float(pitch_range)))
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def get_state_locked(self) -> dict:
        return {
            "preset": self.preset,
            "pitch_hz": round(self.effective_pitch_hz_locked(), 1) if not self.is_bypassed() else 0.0,
            "pitch": round(self.pitch, 2),
            "formant": round(self.formant, 3),
            "pitch_range": round(self.pitch_range, 2),
            "engine": "praat-tdpsola-wsola" if HAS_PRAAT else "bypass",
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

        # Search window covering [search_lo .. search_hi + XFADE]
        region = vals[search_lo : search_hi + self.XFADE]
        corr = correlate(region, self._prev_tail, mode="valid", method="auto")
        if len(corr) == 0:
            return default_start
        best_offset = int(np.argmax(corr))
        return search_lo + best_offset

    def _process_praat_hop_locked(
        self, win_24k: np.ndarray, eff_pitch_hz: float, formant_ratio: float, pitch_range: float
    ) -> np.ndarray:
        seg_len = self.HOP + self.XFADE
        win_rms = float(np.sqrt(np.mean(win_24k * win_24k)))
        if win_rms < 0.0015 or not HAS_PRAAT:
            seg = (
                np.zeros(seg_len, dtype=np.float32)
                if HAS_PRAAT
                else win_24k[self.CENTER_START : self.CENTER_START + seg_len].copy()
            )
        else:
            try:
                snd = parselmouth.Sound(win_24k.astype(np.float64), sampling_frequency=float(self.PROC_SR))
                out_snd = praat_call(
                    snd,
                    "Change gender",
                    75.0,
                    500.0,
                    float(formant_ratio),
                    float(eff_pitch_hz),
                    float(pitch_range),
                    1.0,
                )
                vals = out_snd.values[0].astype(np.float32, copy=False)
                start = self._align_wsola_start(vals)
                end = start + seg_len
                if len(vals) >= end:
                    seg = vals[start:end].copy()
                elif len(vals) > start:
                    seg = np.zeros(seg_len, dtype=np.float32)
                    avail = len(vals) - start
                    seg[:avail] = vals[start:]
                else:
                    seg = np.zeros(seg_len, dtype=np.float32)
            except Exception:
                seg = win_24k[self.CENTER_START : self.CENTER_START + seg_len].astype(np.float32, copy=True)

        # Raised-cosine overlap crossfade (phase-aligned via WSOLA!)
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

            eff_pitch_hz = self.effective_pitch_hz_locked()
            formant_ratio = float(self.formant)
            pitch_range = float(self.pitch_range)
            n_in = len(mono_48k)

            # 1. Anti-alias lowpass + 2x decimate (48 kHz -> 24 kHz)
            filtered_in, self._decim_zi = sosfilt(
                self._decim_sos, mono_48k.astype(np.float64, copy=False), zi=self._decim_zi
            )
            sig_24k = filtered_in[self._decim_phase :: 2].astype(np.float32)
            self._decim_phase = (self._decim_phase + n_in) & 1

            # 2. Accumulate into HOP chunks and run Praat TD-PSOLA + WSOLA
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
                    self._process_praat_hop_locked(self._in_buf, eff_pitch_hz, formant_ratio, pitch_range)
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

            # 3. 2x upsample (24 kHz -> 48 kHz)
            up = np.zeros(need_24k * 2, dtype=np.float64)
            up[::2] = out_24k * 2.0
            out_48k, self._ups_zi = sosfilt(self._ups_sos, up, zi=self._ups_zi)
            out_48k = out_48k[:n_in]

            # 4. Clean female vocal EQ + 9.2 kHz anti-hiss low-pass
            if self._eq_sos is not None:
                out_48k, self._eq_zi = sosfilt(self._eq_sos, out_48k, zi=self._eq_zi)

            # 5. Smooth hysteresis RMS noise gate (no chattering between words)
            in_rms = float(np.sqrt(np.mean(mono_48k * mono_48k)))
            if self._gate_open:
                if in_rms < 0.007:
                    self._gate_open = False
            else:
                if in_rms > 0.012:
                    self._gate_open = True
            target_gate = 1.0 if self._gate_open else 0.0
            alpha = 0.35 if target_gate > self._gate_gain else 0.06
            g_start = self._gate_gain
            self._gate_gain += alpha * (target_gate - self._gate_gain)
            out_48k *= np.linspace(g_start, self._gate_gain, n_in, dtype=np.float64)

            # 6. Transparent soft-knee limiter (unity gain below 0.85 -> zero distortion)
            ax = np.abs(out_48k)
            out_48k = np.where(
                ax <= 0.85,
                out_48k,
                np.sign(out_48k) * (0.85 + 0.13 * np.tanh((ax - 0.85) / 0.13)),
            )
            return out_48k.astype(np.float32)
