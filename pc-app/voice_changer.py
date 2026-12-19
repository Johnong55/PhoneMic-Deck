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
        "pitch": 0.0,
        "formant": 1.00,
        "hp_hz": 0.0,
        "scoop_db": 0.0,
        "presence_db": 0.0,
        "air_db": 0.0,
    },
    "banhbeo": {
        "id": "banhbeo",
        "label": "Gái Bánh Bèo",
        "pitch": 9.5,
        "formant": 1.24,
        "hp_hz": 190.0,
        "scoop_db": -2.8,
        "presence_db": 1.8,
        "air_db": 1.6,
    },
    "vn_girl": {
        "id": "vn_girl",
        "label": "Gái VN Tự Nhiên",
        "pitch": 8.0,
        "formant": 1.20,
        "hp_hz": 175.0,
        "scoop_db": -2.2,
        "presence_db": 1.4,
        "air_db": 1.2,
    },
    "anime": {
        "id": "anime",
        "label": "Anime Cute",
        "pitch": 10.8,
        "formant": 1.28,
        "hp_hz": 205.0,
        "scoop_db": -3.0,
        "presence_db": 2.0,
        "air_db": 1.8,
    },
    "chibi": {
        "id": "chibi",
        "label": "Loli / Chibi",
        "pitch": 12.0,
        "formant": 1.32,
        "hp_hz": 205.0,
        "scoop_db": -2.5,
        "presence_db": 1.6,
        "air_db": 1.8,
    },
    "deep": {
        "id": "deep",
        "label": "Quỷ Trầm",
        "pitch": -5.0,
        "formant": 0.84,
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
            "pitch_hz": 0.0,
            "pitch": VOICE_PRESETS[pid]["pitch"],
            "formant": VOICE_PRESETS[pid]["formant"],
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
    Natural Constant-Ratio Male -> Female / Bánh Bèo / Anime Voice Changer using
    Praat TD-PSOLA ('Override sampling frequency' + 'Resample' + 'To Manipulation' +
    'Multiply frequencies' + 'DurationTier') + WSOLA cross-correlation phase alignment.

    Unlike fixed-median 'Change gender' (which creates Auto-Tune/robotic pitch jumps
    at every window boundary), constant-ratio TD-PSOLA preserves natural Vietnamese
    tonal glides continuously across hops.
    """

    IN_SR = 48000
    PROC_SR = 24000
    WIN = 5760          # 240 ms at 24 kHz
    HOP = 1800          # 75 ms at 24 kHz
    XFADE = 720         # 30 ms at 24 kHz
    MAX_LAG = 144       # ±6 ms WSOLA alignment search
    CENTER_START = 1620 # 67.5 ms into window

    def __init__(self, preset: str = "off", pitch: float = None, formant: float = None):
        self._lock = threading.Lock()

        self.preset = "off"
        self.pitch = 0.0
        self.formant = 1.0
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
            sections.append(_make_peaking_sos(self.IN_SR, 380.0, self.scoop_db, q=1.1))
        if abs(self.presence_db) >= 0.05:
            sections.append(_make_peaking_sos(self.IN_SR, 3100.0, self.presence_db, q=1.0))
        if abs(self.air_db) >= 0.05:
            sections.append(_make_high_shelf_sos(self.IN_SR, 5800.0, self.air_db, q=0.707))
        # Warm 8.5 kHz anti-buzz low-pass keeps airy softness without metallic zing
        sections.append(butter(2, 8500.0, btype="lowpass", fs=self.IN_SR, output="sos"))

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
            and abs(self.pitch) < 0.05
            and abs(self.formant - 1.0) < 0.01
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
            self.hp_hz = float(p["hp_hz"])
            self.scoop_db = float(p["scoop_db"])
            self.presence_db = float(p["presence_db"])
            self.air_db = float(p["air_db"])
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def set_params(self, pitch=None, formant=None) -> dict:
        with self._lock:
            was_bypass = self.is_bypassed()
            if self.preset == "off" and (pitch is not None or formant is not None):
                self.hp_hz = 160.0
                self.scoop_db = -1.5
                self.presence_db = 0.8
                self.air_db = 0.8
            if pitch is not None:
                self.pitch = max(-12.0, min(12.0, float(pitch)))
                self.preset = "custom"
            if formant is not None:
                self.formant = max(0.70, min(1.50, float(formant)))
                self.preset = "custom"
            if self.preset == "custom" and abs(self.pitch) < 0.05 and abs(self.formant - 1.0) < 0.01:
                self.preset = "off"
                self.hp_hz = 0.0
                self.scoop_db = 0.0
                self.presence_db = 0.0
                self.air_db = 0.0
            self._rebuild_eq_locked()
            if was_bypass and not self.is_bypassed():
                self._reset_dsp_state_locked()
            return self.get_state_locked()

    def get_state_locked(self) -> dict:
        return {
            "preset": self.preset,
            "pitch_hz": 0.0,
            "pitch": round(self.pitch, 2),
            "formant": round(self.formant, 3),
            "engine": "praat-const-ratio-psola" if HAS_PRAAT else "bypass",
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

    def _process_praat_hop_locked(self, win_24k: np.ndarray, pitch_mult: float, formant_ratio: float) -> np.ndarray:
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
                if abs(formant_ratio - 1.0) >= 0.005:
                    praat_call(snd, "Override sampling frequency", float(self.PROC_SR) * formant_ratio)
                    snd_rs = praat_call(snd, "Resample", float(self.PROC_SR), 16)
                else:
                    snd_rs = snd

                manip = praat_call(
                    snd_rs, "To Manipulation", 0.01, 75.0 * formant_ratio, 500.0 * formant_ratio
                )
                pt = praat_call(manip, "Extract pitch tier")
                rel_pitch = pitch_mult / formant_ratio
                praat_call(pt, "Multiply frequencies", snd_rs.xmin, snd_rs.xmax, rel_pitch)
                praat_call([manip, pt], "Replace pitch tier")

                if abs(formant_ratio - 1.0) >= 0.005:
                    dt = praat_call(manip, "Extract duration tier")
                    praat_call(dt, "Add point", 0.5 * (snd_rs.xmin + snd_rs.xmax), formant_ratio)
                    praat_call([manip, dt], "Replace duration tier")

                out_snd = praat_call(manip, "Get resynthesis (overlap-add)")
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

            pitch_mult = float(2.0 ** (self.pitch / 12.0))
            formant_ratio = float(self.formant)
            n_in = len(mono_48k)

            # 1. Anti-alias lowpass + 2x decimate (48 kHz -> 24 kHz)
            filtered_in, self._decim_zi = sosfilt(
                self._decim_sos, mono_48k.astype(np.float64, copy=False), zi=self._decim_zi
            )
            sig_24k = filtered_in[self._decim_phase :: 2].astype(np.float32)
            self._decim_phase = (self._decim_phase + n_in) & 1

            # 2. Accumulate into HOP chunks and run constant-ratio Praat TD-PSOLA + WSOLA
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
                    self._process_praat_hop_locked(self._in_buf, pitch_mult, formant_ratio)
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

            # 4. Warm female EQ + 8.2 kHz anti-buzz low-pass
            if self._eq_sos is not None:
                out_48k, self._eq_zi = sosfilt(self._eq_sos, out_48k, zi=self._eq_zi)

            # 5. Smooth hysteresis RMS noise gate
            in_rms = float(np.sqrt(np.mean(mono_48k * mono_48k)))
            if self._gate_open:
                if in_rms < 0.0065:
                    self._gate_open = False
            else:
                if in_rms > 0.011:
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
