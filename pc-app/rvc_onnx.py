import collections
import logging
import os
import re
import threading
import time
from fractions import Fraction

import numpy as np
from scipy.signal import butter, correlate, resample_poly, sosfilt

try:
    import onnxruntime as ort
    HAS_ORT = True
except ImportError:
    ort = None
    HAS_ORT = False

LOG = logging.getLogger("PhoneMicPC")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(APP_DIR)
RVC_DIR = os.path.join(BASE_DIR, "models", "rvc")
VOICES_DIR = os.path.join(RVC_DIR, "voices")
CONTENTVEC_PATH = os.path.join(RVC_DIR, "contentvec_768l12.onnx")
RMVPE_PATH = os.path.join(RVC_DIR, "rmvpe.onnx")

KNOWN_VOICES = {
    "tsukuyomi_v2_40k.onnx": {
        "id": "tsukuyomi",
        "label": "Nữ Tự Nhiên (Tsukuyomi AI)",
        "default_pitch": 11.0,
        "sample_rate": 40000,
    },
    "amitaro_v2_40k.onnx": {
        "id": "amitaro",
        "label": "Nữ Bánh Bèo / Anime (Amitaro AI)",
        "default_pitch": 12.0,
        "sample_rate": 40000,
    },
    "tokina_shigure_v2_40k.onnx": {
        "id": "tokina_shigure",
        "label": "Nữ Nhẹ Nhàng (Tokina AI)",
        "default_pitch": 9.0,
        "sample_rate": 40000,
    },
}

_F0_MIN = 50.0
_F0_MAX = 1100.0
_F0_MEL_MIN = 1127.0 * np.log(1.0 + _F0_MIN / 700.0)
_F0_MEL_MAX = 1127.0 * np.log(1.0 + _F0_MAX / 700.0)
_CENTS_MAPPING = 20.0 * np.arange(360, dtype=np.float64) + 1997.3794084376191


def _infer_sr_from_name(filename: str) -> int:
    fl = filename.lower()
    if "48k" in fl:
        return 48000
    if "32k" in fl:
        return 32000
    if "40k" in fl:
        return 40000
    return 40000


def list_rvc_voices() -> list:
    voices = []
    if not os.path.isdir(VOICES_DIR):
        return voices
    for fn in sorted(os.listdir(VOICES_DIR)):
        if not fn.lower().endswith(".onnx"):
            continue
        full = os.path.join(VOICES_DIR, fn)
        if not os.path.isfile(full) or os.path.getsize(full) < 1_000_000:
            continue
        meta = KNOWN_VOICES.get(fn)
        if meta:
            voices.append({
                "id": meta["id"],
                "label": meta["label"],
                "filename": fn,
                "path": full,
                "default_pitch": float(meta["default_pitch"]),
                "sample_rate": int(meta["sample_rate"]),
            })
        else:
            stem = os.path.splitext(fn)[0]
            vid = re.sub(r"[^a-z0-9_]+", "_", stem.lower()).strip("_") or "custom"
            voices.append({
                "id": vid,
                "label": f"{stem} (AI)",
                "filename": fn,
                "path": full,
                "default_pitch": 11.0,
                "sample_rate": _infer_sr_from_name(fn),
            })
    order = {"tsukuyomi": 0, "amitaro": 1, "tokina_shigure": 2}
    voices.sort(key=lambda v: (order.get(v["id"], 99), v["label"]))
    return voices


def is_rvc_available() -> bool:
    if not HAS_ORT:
        return False
    if not os.path.isfile(CONTENTVEC_PATH):
        return False
    return len(list_rvc_voices()) > 0


def _create_ort_session(path: str, prefer_dml: bool = True, cpu_threads: int = 6):
    if not HAS_ORT:
        raise RuntimeError("Chưa cài onnxruntime-directml")
    avail = ort.get_available_providers()
    providers = []
    if prefer_dml and "DmlExecutionProvider" in avail:
        providers.append("DmlExecutionProvider")
    providers.append("CPUExecutionProvider")

    last_exc = None
    for prov in providers:
        try:
            so = ort.SessionOptions()
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            so.enable_mem_pattern = False
            so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            if prov == "CPUExecutionProvider":
                so.intra_op_num_threads = max(1, int(cpu_threads))
            so.log_severity_level = 3
            sess = ort.InferenceSession(path, sess_options=so, providers=[prov])
            active = sess.get_providers()[0] if sess.get_providers() else prov
            return sess, active
        except Exception as exc:
            last_exc = exc
            LOG.warning("Khong mo duoc ONNX %s voi %s: %s", os.path.basename(path), prov, exc)
    raise RuntimeError(f"Không thể nạp ONNX {path}: {last_exc}")


def _build_slaney_htk_mel_filterbank(
    sr: int = 16000, n_fft: int = 1024, n_mels: int = 128, fmin: float = 30.0, fmax: float = 8000.0
) -> np.ndarray:
    """Matches librosa.filters.mel(sr=16000, n_fft=1024, n_mels=128, fmin=30, fmax=8000, htk=True, norm='slaney')."""
    def hz_to_mel(hz):
        return 2595.0 * np.log10(1.0 + hz / 700.0)

    def mel_to_hz(mel):
        return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)

    fftfreqs = np.linspace(0.0, sr / 2.0, n_fft // 2 + 1)
    mel_f = mel_to_hz(np.linspace(hz_to_mel(fmin), hz_to_mel(fmax), n_mels + 2))
    fdiff = np.diff(mel_f)
    ramps = np.subtract.outer(mel_f, fftfreqs)
    weights = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for i in range(n_mels):
        lower = -ramps[i] / max(fdiff[i], 1e-12)
        upper = ramps[i + 2] / max(fdiff[i + 1], 1e-12)
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))
    enorm = 2.0 / np.maximum(mel_f[2 : n_mels + 2] - mel_f[:n_mels], 1e-12)
    weights *= enorm[:, np.newaxis]
    return weights.astype(np.float32)


def _resample_audio(audio: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(audio) == 0:
        return audio.astype(np.float32, copy=False)
    frac = Fraction(int(dst_sr), int(src_sr)).limit_denominator(100)
    out = resample_poly(audio.astype(np.float32, copy=False), frac.numerator, frac.denominator)
    return out.astype(np.float32, copy=False)


def extract_yin_f0_16k(
    audio_16k: np.ndarray,
    target_frames: int,
    sr: int = 16000,
    frame_len: int = 480,
    step: int = 160,
    fmin: float = 65.0,
    fmax: float = 380.0,
    cmnd_thresh: float = 0.24,
    speaker_f0_ema: float = 0.0,
) -> tuple:
    """
    Ultra-fast vectorized YIN F0 detector at 16 kHz (~1.5 ms per 320 ms window).
    Strictly gates unvoiced consonants (s, x, kh, ph, th) & breath to 0 Hz and
    prevents octave jumps while preserving Vietnamese 6-tone contours & glottal breaks.
    """
    x = audio_16k.astype(np.float32, copy=False)
    need_len = (target_frames - 1) * step + frame_len
    if len(x) < need_len:
        pad_left = frame_len // 2
        pad_right = max(0, need_len - len(x) - pad_left)
        x = np.pad(x, (pad_left, pad_right), mode="constant")

    tau_min = max(2, int(sr / fmax))
    tau_max = min(frame_len // 2, int(sr / fmin))
    w_len = frame_len - tau_max
    if w_len < 64:
        return np.zeros(target_frames, dtype=np.float32), speaker_f0_ema

    # Build frame matrix (target_frames, frame_len)
    idx = np.arange(frame_len)[None, :] + (np.arange(target_frames) * step)[:, None]
    idx = np.clip(idx, 0, len(x) - 1)
    frames = x[idx]  # (T, frame_len)

    # Energy & ZCR unvoiced gate (s, x, kh, ph, th have high ZCR + lower low-band periodicity)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    zcr = np.mean(frames[:, :-1] * frames[:, 1:] < 0.0, axis=1)
    cand_voiced = (rms > 0.008) & (zcr < 0.28)

    f0 = np.zeros(target_frames, dtype=np.float32)
    if not np.any(cand_voiced):
        return f0, speaker_f0_ema

    # Vectorized difference function via FFT autocorrelation
    v_frames = frames[cand_voiced]  # (M, frame_len)
    n_fft = 1
    while n_fft < 2 * frame_len:
        n_fft *= 2
    x0 = v_frames[:, :w_len]
    spec_f = np.fft.rfft(v_frames, n=n_fft, axis=1)
    spec_x = np.fft.rfft(x0, n=n_fft, axis=1)
    r = np.fft.irfft(spec_f * np.conj(spec_x), n=n_fft, axis=1)[:, : tau_max + 1]

    e0 = np.sum(x0 * x0, axis=1, keepdims=True)
    csum = np.concatenate([np.zeros((len(v_frames), 1), dtype=np.float32), np.cumsum(v_frames * v_frames, axis=1)], axis=1)
    taus = np.arange(tau_max + 1)
    e_tau = csum[:, taus + w_len] - csum[:, taus]
    d = np.maximum(0.0, e0 + e_tau - 2.0 * r)
    d[:, 0] = 0.0

    cum_d = np.cumsum(d[:, 1:], axis=1)
    cmnd = np.ones_like(d)
    cmnd[:, 1:] = d[:, 1:] * np.arange(1, tau_max + 1)[None, :] / (cum_d + 1e-12)

    sub = cmnd[:, tau_min : tau_max + 1]
    min_vals = np.min(sub, axis=1)
    local_f0 = np.zeros(len(v_frames), dtype=np.float32)

    for i in range(len(v_frames)):
        if min_vals[i] > cmnd_thresh:
            continue
        row = sub[i]
        hits = np.where(row < cmnd_thresh)[0]
        if len(hits) > 0:
            k = int(hits[0])
            while k + 1 < len(row) and row[k + 1] < row[k]:
                k += 1
        else:
            k = int(np.argmin(row))
        tau = tau_min + k
        # Parabolic interpolation around tau
        if 1 <= tau < tau_max:
            y0, y1, y2 = cmnd[i, tau - 1], cmnd[i, tau], cmnd[i, tau + 1]
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > 1e-9:
                delta = 0.5 * (y0 - y2) / denom
                tau_f = float(tau) + float(np.clip(delta, -0.5, 0.5))
            else:
                tau_f = float(tau)
        else:
            tau_f = float(tau)
        hz = sr / max(tau_f, 1.0)
        if fmin <= hz <= fmax:
            local_f0[i] = hz

    f0[cand_voiced] = local_f0

    # Octave-jump guard using speaker F0 EMA
    ema = float(speaker_f0_ema)
    for t in range(target_frames):
        v = float(f0[t])
        if v <= 0.0:
            continue
        if ema > 40.0:
            if v > 1.85 * ema and (v * 0.5) >= fmin:
                v *= 0.5
            elif v < 0.54 * ema and (v * 2.0) <= fmax:
                v *= 2.0
            ema = 0.90 * ema + 0.10 * v
        else:
            ema = v
        f0[t] = v

    # Very light 3-tap smoothing strictly inside contiguous voiced runs (preserves thanh nga/nang breaks!)
    out_f0 = f0.copy()
    for t in range(1, target_frames - 1):
        if f0[t - 1] > 0.0 and f0[t] > 0.0 and f0[t + 1] > 0.0:
            out_f0[t] = 0.2 * f0[t - 1] + 0.6 * f0[t] + 0.2 * f0[t + 1]
    return out_f0, ema


class RmvpeOnnx:
    def __init__(self, model_path: str, prefer_dml: bool = True):
        self.sess, self.provider = _create_ort_session(model_path, prefer_dml=prefer_dml)
        inps = self.sess.get_inputs()
        self.in_name = inps[0].name
        self.in_shape = list(inps[0].shape)
        self.out_name = self.sess.get_outputs()[0].name
        self.has_threshold_input = any("thresh" in i.name.lower() for i in inps)
        self.thresh_name = next((i.name for i in inps if "thresh" in i.name.lower()), None)
        self.is_waveform = (len(self.in_shape) == 2) or ("wave" in self.in_name.lower())
        self.mel_first = (len(self.in_shape) == 3 and self.in_shape[1] == 128)

        self.n_fft = 1024
        self.hop = 160
        self.sr = 16000
        self.window = np.hanning(self.n_fft + 1)[:-1].astype(np.float32)
        self.mel_basis = _build_slaney_htk_mel_filterbank(
            sr=self.sr, n_fft=self.n_fft, n_mels=128, fmin=30.0, fmax=8000.0
        )

    def _compute_log_mel(self, audio_16k: np.ndarray) -> tuple:
        x = audio_16k.astype(np.float32, copy=False)
        pad_amt = self.n_fft // 2
        if len(x) <= pad_amt:
            x = np.pad(x, (pad_amt, pad_amt), mode="constant")
        else:
            x = np.pad(x, (pad_amt, pad_amt), mode="reflect")
        n_frames = 1 + (len(x) - self.n_fft) // self.hop
        strides = (x.strides[0] * self.hop, x.strides[0])
        frames = np.lib.stride_tricks.as_strided(x, shape=(n_frames, self.n_fft), strides=strides)
        spec = np.abs(np.fft.rfft(frames * self.window, n=self.n_fft, axis=-1))
        mel = np.dot(spec, self.mel_basis.T)
        log_mel = np.log(np.clip(mel, 1e-5, None)).astype(np.float32)
        return log_mel, n_frames

    def _decode_salience(self, hidden: np.ndarray, threshold: float = 0.03) -> np.ndarray:
        t_len = hidden.shape[0]
        f0 = np.zeros(t_len, dtype=np.float32)
        centers = np.argmax(hidden, axis=1)
        idx_grid = np.arange(9)[None, :] - 4
        padded_h = np.pad(hidden, ((0, 0), (4, 4)), mode="constant")
        padded_c = np.pad(_CENTS_MAPPING, (4, 4), mode="constant")

        local_idx = centers[:, None] + 4 + idx_grid
        rows = np.arange(t_len)[:, None]
        local_sal = padded_h[rows, local_idx]
        local_cents = padded_c[local_idx]
        denom = np.sum(local_sal, axis=1)
        max_sal = np.max(hidden, axis=1)
        voiced = (max_sal > threshold) & (denom > 1e-8)
        cents_pred = np.zeros(t_len, dtype=np.float64)
        cents_pred[voiced] = np.sum(local_sal[voiced] * local_cents[voiced], axis=1) / denom[voiced]
        f0[voiced] = (10.0 * (2.0 ** (cents_pred[voiced] / 1200.0))).astype(np.float32)
        f0[f0 < 40.0] = 0.0
        return f0

    def extract_f0(self, audio_16k: np.ndarray, target_frames: int, threshold: float = 0.03) -> np.ndarray:
        if self.is_waveform:
            feed = {self.in_name: audio_16k[None, :].astype(np.float32)}
            if self.has_threshold_input and self.thresh_name:
                feed[self.thresh_name] = np.array([threshold], dtype=np.float32)
            out = self.sess.run([self.out_name], feed)[0].reshape(-1).astype(np.float32)
        else:
            log_mel, n_frames = self._compute_log_mel(audio_16k)
            pad_frames = (32 - (n_frames % 32)) % 32
            if pad_frames > 0:
                log_mel = np.pad(log_mel, ((0, pad_frames), (0, 0)), mode="constant")
            mel_in = log_mel.T[None, :, :] if self.mel_first else log_mel[None, :, :]
            sal = self.sess.run([self.out_name], {self.in_name: mel_in})[0]
            if sal.ndim == 3:
                sal = sal[0]
            if sal.shape[-1] != 360 and sal.shape[0] == 360:
                sal = sal.T
            sal = sal[:n_frames, :]
            out = self._decode_salience(sal, threshold=threshold)

        if len(out) < target_frames:
            out = np.pad(out, (0, target_frames - len(out)), mode="edge" if len(out) > 0 else "constant")
        elif len(out) > target_frames:
            out = out[:target_frames]
        return out


class ContentVecOnnx:
    def __init__(self, model_path: str, prefer_dml: bool = False, cpu_threads: int = 6):
        # FP32 ContentVec on Zen 4 CPU (~42 ms) avoids GPU contention with DirectML RVC generator!
        self.sess, self.provider = _create_ort_session(model_path, prefer_dml=prefer_dml, cpu_threads=cpu_threads)
        inps = self.sess.get_inputs()
        self.in_name = inps[0].name
        self.in_shape = list(inps[0].shape)
        self.mask_name = next((i.name for i in inps if "mask" in i.name.lower()), None)
        self.out_name = self.sess.get_outputs()[0].name
        self.is_3d = len(self.in_shape) == 3

    def extract_features(self, audio_16k: np.ndarray, target_frames: int) -> np.ndarray:
        x = audio_16k.astype(np.float32, copy=False)
        min_samples = max(len(x), target_frames * 160)
        if len(x) < min_samples:
            x = np.pad(x, (0, min_samples - len(x)), mode="constant")
        feed = {self.in_name: x[None, None, :] if self.is_3d else x[None, :]}
        if self.mask_name is not None:
            feed[self.mask_name] = np.ones((1, len(x)), dtype=np.int64)
        feats = self.sess.run([self.out_name], feed)[0]
        if feats.ndim == 3 and feats.shape[-1] != 768 and feats.shape[1] == 768:
            feats = np.transpose(feats, (0, 2, 1))
        feats = np.repeat(feats, 2, axis=1)
        cur_t = feats.shape[1]
        if cur_t < target_frames:
            last = feats[:, -1:, :]
            feats = np.concatenate([feats, np.repeat(last, target_frames - cur_t, axis=1)], axis=1)
        elif cur_t > target_frames:
            feats = feats[:, :target_frames, :]
        return feats.astype(np.float32, copy=False)


class RvcVoiceModelOnnx:
    def __init__(self, model_path: str, sample_rate: int = 40000, prefer_dml: bool = True):
        self.model_path = model_path
        self.sample_rate = int(sample_rate)
        self.sess, self.provider = _create_ort_session(model_path, prefer_dml=prefer_dml)
        self.inputs = {i.name: i for i in self.sess.get_inputs()}
        self.out_name = self.sess.get_outputs()[0].name
        feat_inp = self.inputs.get("feats") or self.inputs.get("phone")
        self.is_half = feat_inp is not None and "float16" in feat_inp.type
        self.pitchf_half = "pitchf" in self.inputs and "float16" in self.inputs["pitchf"].type
        self.has_rnd = "rnd" in self.inputs
        self.is_w_okada = "feats" in self.inputs

    def infer(self, feats: np.ndarray, pitch: np.ndarray, pitchf: np.ndarray, speaker_id: int = 0) -> np.ndarray:
        seq_len = int(feats.shape[1])
        feats_in = feats.astype(np.float16 if self.is_half else np.float32, copy=False)
        pitchf_in = pitchf[None, :].astype(np.float16 if self.pitchf_half else np.float32, copy=False)
        pitch_in = pitch[None, :].astype(np.int64, copy=False)
        p_len = np.array([seq_len], dtype=np.int64)
        sid = np.array([int(speaker_id)], dtype=np.int64)

        if self.is_w_okada:
            feed = {
                "feats": feats_in,
                "p_len": p_len,
                "pitch": pitch_in,
                "pitchf": pitchf_in,
                "sid": sid,
            }
        else:
            feed = {
                "phone": feats_in,
                "phone_lengths": p_len,
                "pitch": pitch_in,
                "pitchf": pitchf_in,
                "ds": sid,
            }
            if self.has_rnd:
                rnd = np.random.randn(1, 192, seq_len).astype(np.float16 if self.is_half else np.float32)
                feed["rnd"] = rnd

        audio = self.sess.run([self.out_name], feed)[0]
        y = np.asarray(audio, dtype=np.float32).reshape(-1)
        if not np.all(np.isfinite(y)):
            y = np.nan_to_num(y, nan=0.0, posinf=0.0, neginf=0.0)
        return np.clip(y, -1.0, 1.0)


def f0_to_coarse_pitch(f0_hz: np.ndarray, f0_up_key: float) -> tuple:
    """Constant-ratio F0 transposition (zero musical-note quantization!) -> RVC (coarse, continuous)."""
    f0_shifted = np.zeros_like(f0_hz, dtype=np.float32)
    voiced = f0_hz > 0.0
    if np.any(voiced):
        ratio = float(2.0 ** (float(f0_up_key) / 12.0))
        f0_shifted[voiced] = np.clip(f0_hz[voiced] * ratio, _F0_MIN, _F0_MAX)

    f0_mel = np.zeros_like(f0_shifted, dtype=np.float32)
    f0_mel[voiced] = 1127.0 * np.log(1.0 + f0_shifted[voiced] / 700.0)
    f0_mel[voiced] = (f0_mel[voiced] - _F0_MEL_MIN) * 254.0 / (_F0_MEL_MAX - _F0_MEL_MIN) + 1.0
    f0_mel = np.clip(f0_mel, 1.0, 255.0)
    coarse = np.rint(f0_mel).astype(np.int64)
    return coarse, f0_shifted


class RvcRealtimeEngine:
    """
    Ultra-low-latency hybrid RVC v2 streaming engine:
      - ContentVec FP32 on Zen 4 CPU (~42 ms)
      - Vectorized YIN F0 (~1.5 ms, default) or RMVPE ONNX (optional)
      - RVC v2 FP16 generator exclusively on AMD Radeon 780M DirectML (~122 ms at fixed T=32!)
    Total window is FIXED at 320 ms (T=32 frames) so DirectML NEVER reallocates dynamic shapes.
    Silence produces ZERO stale FIFO backlog for instant speech onset.
    """

    IN_SR = 48000
    PROC_SR = 16000
    FIXED_T = 32          # 320 ms fixed window (zero DirectML realloc!)
    TOTAL_MS = 320
    SOLA_MS = 20
    SOLA_SEARCH_MS = 10

    def __init__(self, voice_id: str = "tsukuyomi", pitch: float = 11.0, block_ms: int = 200, f0_method: str = "yin"):
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self.voice_id = voice_id
        self.pitch = float(pitch)
        self.block_ms = max(140, min(260, int(block_ms)))
        self.f0_method = "rmvpe" if str(f0_method).lower() == "rmvpe" else "yin"
        self.total_ms = self.TOTAL_MS
        self.extra_ms = self.TOTAL_MS - self.block_ms

        self._contentvec = None
        self._rmvpe = None
        self._voice_model = None
        self._loaded_voice_id = None
        self._ready = False
        self._loading = False
        self._load_error = ""
        self._provider = "unloaded"
        self._infer_ms_ema = 0.0
        self._speaker_f0_ema = 0.0
        self._was_voiced = False

        self._hp_sos = butter(2, 90.0, btype="highpass", fs=self.IN_SR, output="sos")
        self._hp_zi = np.zeros((self._hp_sos.shape[0], 2), dtype=np.float64)

        self._update_geometry_locked()

        # Non-blocking streaming worker state (maxlen=1 -> always freshest block, never stacks lag!)
        self._in_ring = np.zeros(self._total_samples_48k, dtype=np.float32)
        self._in_pending = np.empty(0, dtype=np.float32)
        self._in_cond = threading.Condition()
        self._job_queue = collections.deque(maxlen=1)
        self._out_fifo = np.empty(0, dtype=np.float32)
        self._out_lock = threading.Lock()
        self._sola_tail = np.zeros(self._sola_samples_48k, dtype=np.float32)
        self._worker_stop = False
        self._worker_thread = None

    def _update_geometry_locked(self):
        self.block_ms = max(140, min(260, int(self.block_ms)))
        self.total_ms = self.TOTAL_MS
        self.extra_ms = self.TOTAL_MS - self.block_ms
        self._total_frames = self.FIXED_T
        self._block_samples_48k = int(self.IN_SR * self.block_ms / 1000)
        self._total_samples_48k = int(self.IN_SR * self.total_ms / 1000)
        self._total_samples_16k = self.FIXED_T * 160  # 5120 samples
        self._sola_samples_48k = int(self.IN_SR * self.SOLA_MS / 1000)
        self._sola_search_48k = int(self.IN_SR * self.SOLA_SEARCH_MS / 1000)
        self._fade_in = np.linspace(0.0, 1.0, self._sola_samples_48k, dtype=np.float32)
        self._fade_out = 1.0 - self._fade_in

    def is_ready(self) -> bool:
        return self._ready

    def get_provider(self) -> str:
        return self._provider

    def get_infer_ms(self) -> float:
        return round(self._infer_ms_ema, 1)

    def get_load_error(self) -> str:
        return self._load_error

    def _find_voice_meta(self, voice_id: str):
        voices = list_rvc_voices()
        if not voices:
            return None
        for v in voices:
            if v["id"] == voice_id:
                return v
        return voices[0]

    def _ensure_rmvpe_locked(self):
        if self._rmvpe is None and os.path.isfile(RMVPE_PATH):
            LOG.info("RVC: Dang nap RMVPE ONNX (lazy)...")
            # Run RMVPE on CPU so Radeon 780M stays dedicated to RVC generator (zero GPU contention!)
            self._rmvpe = RmvpeOnnx(RMVPE_PATH, prefer_dml=False)

    def ensure_loaded(self, voice_id: str = None) -> bool:
        if not is_rvc_available():
            self._load_error = "Thiếu model RVC ONNX hoặc onnxruntime-directml"
            return False

        target_id = voice_id or self.voice_id
        with self._infer_lock:
            if self._ready and self._loaded_voice_id == target_id and self._voice_model is not None:
                if self.f0_method == "rmvpe":
                    self._ensure_rmvpe_locked()
                return True
            self._loading = True
            self._load_error = ""
            try:
                if self._contentvec is None:
                    LOG.info("RVC: Dang nap ContentVec FP32 (CPU Zen4)...")
                    self._contentvec = ContentVecOnnx(CONTENTVEC_PATH, prefer_dml=False, cpu_threads=6)
                if self.f0_method == "rmvpe":
                    self._ensure_rmvpe_locked()

                meta = self._find_voice_meta(target_id)
                if meta is None:
                    raise RuntimeError("Không tìm thấy file .onnx giọng nữ trong models/rvc/voices/")
                if self._voice_model is None or self._loaded_voice_id != meta["id"]:
                    LOG.info("RVC: Dang nap giong %s (%s) tren GPU DirectML...", meta["label"], meta["filename"])
                    self._voice_model = RvcVoiceModelOnnx(
                        meta["path"], sample_rate=meta["sample_rate"], prefer_dml=True
                    )
                    self._loaded_voice_id = meta["id"]
                    self.voice_id = meta["id"]

                self._provider = f"CPU+{self._voice_model.provider}"
                # Warmup fixed T=32 (320 ms) DirectML shader cache once
                dummy = np.zeros(self._total_samples_16k, dtype=np.float32)
                self._infer_fixed_t32_16k(dummy, self.pitch, update_metrics=False)
                self._ready = True
                self._ensure_worker_started()
                LOG.info(
                    "RVC san sang! voice=%s provider=%s f0=%s window=%dms block=%dms",
                    self.voice_id, self._provider, self.f0_method, self.total_ms, self.block_ms,
                )
                return True
            except Exception as exc:
                self._load_error = str(exc)
                LOG.error("RVC loi nap model: %s", exc)
                return False
            finally:
                self._loading = False

    def set_config(self, voice_id: str = None, pitch: float = None, block_ms: int = None, f0_method: str = None):
        need_reload = False
        with self._lock:
            if voice_id is not None and voice_id != self._loaded_voice_id:
                self.voice_id = str(voice_id)
                need_reload = True
            if pitch is not None:
                self.pitch = max(-16.0, min(16.0, float(pitch)))
            if block_ms is not None:
                new_b = max(140, min(260, int(block_ms)))
                if new_b != self.block_ms:
                    self.block_ms = new_b
                    self._update_geometry_locked()
            if f0_method is not None:
                fm = "rmvpe" if str(f0_method).lower() == "rmvpe" else "yin"
                if fm != self.f0_method:
                    self.f0_method = fm
                    if fm == "rmvpe" and self._rmvpe is None:
                        need_reload = True
        if need_reload and self._ready:
            threading.Thread(target=self.ensure_loaded, args=(self.voice_id,), daemon=True).start()

    def _ensure_worker_started(self):
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._worker_stop = False
        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="RVC-Worker")
        self._worker_thread.start()

    def reset_stream(self):
        with self._lock:
            self._in_ring.fill(0.0)
            self._in_pending = np.empty(0, dtype=np.float32)
            self._sola_tail = np.zeros(self._sola_samples_48k, dtype=np.float32)
            self._hp_zi.fill(0.0)
            self._was_voiced = False
            self._speaker_f0_ema = 0.0
        with self._in_cond:
            self._job_queue.clear()
        with self._out_lock:
            self._out_fifo = np.empty(0, dtype=np.float32)

    def _post_process_48k(self, y: np.ndarray) -> np.ndarray:
        if len(y) == 0:
            return y
        y_hp, self._hp_zi = sosfilt(self._hp_sos, y.astype(np.float64, copy=False), zi=self._hp_zi)
        out = y_hp.astype(np.float32, copy=False)
        abs_y = np.abs(out)
        over = abs_y > 0.85
        if np.any(over):
            out[over] = np.sign(out[over]) * (0.85 + 0.14 * np.tanh((abs_y[over] - 0.85) / 0.14))
        return np.clip(out, -0.99, 0.99)

    def _infer_fixed_t32_16k(
        self, audio_16k: np.ndarray, pitch_shift: float, f0_override: np.ndarray = None, update_metrics: bool = True
    ) -> np.ndarray:
        t0 = time.perf_counter()
        target_len = self._total_samples_16k  # exact 5120 samples (T=32)
        if len(audio_16k) != target_len:
            if len(audio_16k) < target_len:
                audio_16k = np.pad(audio_16k, (0, target_len - len(audio_16k)), mode="constant")
            else:
                audio_16k = audio_16k[-target_len:]

        feats = self._contentvec.extract_features(audio_16k, self.FIXED_T)
        if f0_override is not None:
            f0_hz = f0_override[: self.FIXED_T]
            if len(f0_hz) < self.FIXED_T:
                f0_hz = np.pad(f0_hz, (0, self.FIXED_T - len(f0_hz)), mode="constant")
        elif self.f0_method == "rmvpe" and self._rmvpe is not None:
            f0_hz = self._rmvpe.extract_f0(audio_16k, self.FIXED_T, threshold=0.03)
        else:
            f0_hz, self._speaker_f0_ema = extract_yin_f0_16k(
                audio_16k, self.FIXED_T, speaker_f0_ema=self._speaker_f0_ema
            )

        coarse, pitchf = f0_to_coarse_pitch(f0_hz, pitch_shift)
        raw_out = self._voice_model.infer(feats, coarse, pitchf, speaker_id=0)
        y_48k = _resample_audio(raw_out, self._voice_model.sample_rate, self.IN_SR)

        if update_metrics:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if self._infer_ms_ema <= 0.0:
                self._infer_ms_ema = elapsed_ms
            else:
                self._infer_ms_ema = 0.70 * self._infer_ms_ema + 0.30 * elapsed_ms
        return y_48k

    def _sola_append(self, y_win_48k: np.ndarray, block_len: int) -> np.ndarray:
        sola = self._sola_samples_48k
        search = self._sola_search_48k
        need = block_len + sola
        if len(y_win_48k) < need:
            y_win_48k = np.pad(y_win_48k, (need - len(y_win_48k), 0), mode="constant")

        default_start = len(y_win_48k) - need
        s_lo = max(0, default_start - search)
        s_hi = min(len(y_win_48k) - need, default_start + search)
        start = default_start
        if s_hi > s_lo and float(np.dot(self._sola_tail, self._sola_tail)) > 1e-6:
            region = y_win_48k[s_lo : s_hi + sola]
            corr = correlate(region, self._sola_tail, mode="valid", method="auto")
            if len(corr) > 0:
                start = s_lo + int(np.argmax(corr))

        seg = y_win_48k[start : start + need]
        blended = self._sola_tail * self._fade_out + seg[:sola] * self._fade_in
        out = np.concatenate((blended, seg[sola:block_len]))
        self._sola_tail = seg[block_len : block_len + sola].copy()
        return out

    def _worker_loop(self):
        while not self._worker_stop:
            with self._in_cond:
                while not self._job_queue and not self._worker_stop:
                    self._in_cond.wait(timeout=0.5)
                if self._worker_stop:
                    break
                win_48k, block_len, pitch_val = self._job_queue.popleft()

            try:
                recent_rms = float(np.sqrt(np.mean(win_48k[-block_len:] ** 2))) if block_len > 0 else 0.0
                if recent_rms < 0.0045:
                    # ZERO stale-silence backlog! Emit short fade-out tail ONCE, then nothing while silent.
                    if self._was_voiced:
                        tail = self._sola_tail * np.linspace(1.0, 0.0, len(self._sola_tail), dtype=np.float32)
                        self._sola_tail.fill(0.0)
                        self._was_voiced = False
                        with self._out_lock:
                            self._out_fifo = np.concatenate((self._out_fifo, tail)) if len(self._out_fifo) > 0 else tail
                    continue

                win_16k = _resample_audio(win_48k, self.IN_SR, self.PROC_SR)
                with self._infer_lock:
                    if not self._ready or self._voice_model is None:
                        continue
                    y_48k = self._infer_fixed_t32_16k(win_16k, pitch_val, update_metrics=True)
                out_block = self._sola_append(y_48k, block_len)
                out_block = self._post_process_48k(out_block)
                self._was_voiced = True

                # Strict FIFO cap so delay can NEVER drift above block_ms + 30 ms!
                max_fifo = block_len + 1440
                with self._out_lock:
                    combined = np.concatenate((self._out_fifo, out_block)) if len(self._out_fifo) > 0 else out_block
                    if len(combined) > max_fifo:
                        combined = combined[-max_fifo:]
                    self._out_fifo = combined
            except Exception as exc:
                LOG.warning("RVC worker loi suy luan: %s", exc)

    def process_streaming(self, mono_48k: np.ndarray) -> np.ndarray:
        if not self._ready:
            if not self._loading:
                threading.Thread(target=self.ensure_loaded, args=(self.voice_id,), daemon=True).start()
            return np.zeros(len(mono_48k), dtype=np.float32)

        n_in = len(mono_48k)
        with self._lock:
            self._in_pending = np.concatenate((self._in_pending, mono_48k)) if len(self._in_pending) > 0 else mono_48k.copy()
            while len(self._in_pending) >= self._block_samples_48k:
                b_len = self._block_samples_48k
                new_block = self._in_pending[:b_len]
                self._in_pending = self._in_pending[b_len:]
                self._in_ring = np.roll(self._in_ring, -b_len)
                self._in_ring[-b_len:] = new_block
                snap = self._in_ring.copy()
                pitch_val = self.pitch
                with self._in_cond:
                    self._job_queue.append((snap, b_len, pitch_val))
                    self._in_cond.notify()

        with self._out_lock:
            if len(self._out_fifo) >= n_in:
                out = self._out_fifo[:n_in].copy()
                self._out_fifo = self._out_fifo[n_in:]
                return out
            elif len(self._out_fifo) > 0:
                out = np.zeros(n_in, dtype=np.float32)
                take = len(self._out_fifo)
                out[:take] = self._out_fifo
                self._out_fifo = np.empty(0, dtype=np.float32)
                return out
            return np.zeros(n_in, dtype=np.float32)

    def process_offline(self, mono_48k: np.ndarray, pitch_override: float = None) -> np.ndarray:
        """
        Convert a full clip using FIXED T=32 (320 ms) overlapping windows + 20 ms SOLA crossfade
        so DirectML's T=32 shader cache is NEVER invalidated during A/B comparisons!
        """
        if mono_48k is None or len(mono_48k) == 0:
            return mono_48k
        if not self.ensure_loaded(self.voice_id):
            raise RuntimeError(self._load_error or "RVC chưa sẵn sàng")

        pitch_val = self.pitch if pitch_override is None else float(pitch_override)
        n_orig = len(mono_48k)
        audio_16k = _resample_audio(mono_48k, self.IN_SR, self.PROC_SR)
        total_frames = max(self.FIXED_T, int(np.ceil(len(audio_16k) / 160.0)))

        # Compute full-clip F0 once for smooth Vietnamese tone continuity
        with self._infer_lock:
            if os.path.isfile(RMVPE_PATH):
                self._ensure_rmvpe_locked()
            if self._rmvpe is not None:
                full_f0 = self._rmvpe.extract_f0(audio_16k, total_frames, threshold=0.03)
            else:
                full_f0, _ = extract_yin_f0_16k(audio_16k, total_frames)

        win_16k = self._total_samples_16k  # 5120 (320 ms)
        hop_16k = 2560                     # 160 ms hop (50% overlap)
        hop_48k = hop_16k * 3
        sola = self._sola_samples_48k      # 960 (20 ms)
        fade_in = np.linspace(0.0, 1.0, sola, dtype=np.float32)
        fade_out = 1.0 - fade_in

        pad_len = max(0, win_16k - len(audio_16k)) + hop_16k
        padded_16k = np.pad(audio_16k, (0, pad_len), mode="constant")
        padded_f0 = np.pad(full_f0, (0, self.FIXED_T + 16), mode="constant")

        pieces = []
        prev_tail = None
        pos = 0
        while pos < len(audio_16k):
            chunk_16k = padded_16k[pos : pos + win_16k]
            f0_idx = pos // 160
            f0_chunk = padded_f0[f0_idx : f0_idx + self.FIXED_T]
            with self._infer_lock:
                y_win = self._infer_fixed_t32_16k(
                    chunk_16k, pitch_val, f0_override=f0_chunk, update_metrics=False
                )
            # Take central steady region [sola .. hop_48k + sola] to avoid window edge artifacts
            start = max(0, (len(y_win) - hop_48k - sola) // 2)
            seg = y_win[start : start + hop_48k + sola]
            if len(seg) < hop_48k + sola:
                seg = np.pad(seg, (0, hop_48k + sola - len(seg)), mode="constant")
            if prev_tail is None:
                pieces.append(seg[:hop_48k])
            else:
                blended = prev_tail * fade_out + seg[:sola] * fade_in
                pieces.append(np.concatenate((blended, seg[sola:hop_48k])))
            prev_tail = seg[hop_48k : hop_48k + sola].copy()
            pos += hop_16k

        out = np.concatenate(pieces)[:n_orig]
        if len(out) < n_orig:
            out = np.pad(out, (0, n_orig - len(out)), mode="constant")

        hp_sos = butter(2, 90.0, btype="highpass", fs=self.IN_SR, output="sos")
        out = sosfilt(hp_sos, out.astype(np.float64)).astype(np.float32)
        abs_y = np.abs(out)
        over = abs_y > 0.88
        if np.any(over):
            out[over] = np.sign(out[over]) * (0.88 + 0.11 * np.tanh((abs_y[over] - 0.88) / 0.11))
        return np.clip(out, -0.99, 0.99)
