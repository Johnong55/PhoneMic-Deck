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
    if not (os.path.isfile(CONTENTVEC_PATH) and os.path.isfile(RMVPE_PATH)):
        return False
    return len(list_rvc_voices()) > 0


def _create_ort_session(path: str, prefer_dml: bool = True):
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
        self.window = np.hanning(self.n_fft + 1)[:-1].astype(np.float32)  # periodic Hann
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
        spec = np.abs(np.fft.rfft(frames * self.window, n=self.n_fft, axis=-1))  # magnitude
        mel = np.dot(spec, self.mel_basis.T)  # (n_frames, 128)
        log_mel = np.log(np.clip(mel, 1e-5, None)).astype(np.float32)
        return log_mel, n_frames

    def _decode_salience(self, hidden: np.ndarray, threshold: float = 0.03) -> np.ndarray:
        # hidden: (T, 360)
        t_len = hidden.shape[0]
        f0 = np.zeros(t_len, dtype=np.float32)
        centers = np.argmax(hidden, axis=1)
        idx_grid = np.arange(9)[None, :] - 4
        padded_h = np.pad(hidden, ((0, 0), (4, 4)), mode="constant")
        padded_c = np.pad(_CENTS_MAPPING, (4, 4), mode="constant")

        local_idx = centers[:, None] + 4 + idx_grid  # (T, 9)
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
            if self.mel_first:
                mel_in = log_mel.T[None, :, :]  # (1, 128, T_pad)
            else:
                mel_in = log_mel[None, :, :]  # (1, T_pad, 128)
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
    def __init__(self, model_path: str, prefer_dml: bool = True):
        self.sess, self.provider = _create_ort_session(model_path, prefer_dml=prefer_dml)
        inps = self.sess.get_inputs()
        self.in_name = inps[0].name
        self.in_shape = list(inps[0].shape)
        self.mask_name = next((i.name for i in inps if "mask" in i.name.lower()), None)
        self.out_name = self.sess.get_outputs()[0].name
        self.is_3d = len(self.in_shape) == 3

    def extract_features(self, audio_16k: np.ndarray, target_frames: int) -> np.ndarray:
        x = audio_16k.astype(np.float32, copy=False)
        # Pad slightly so Conv1d produces >= ceil(target_frames/2) frames without losing edges
        min_samples = max(len(x), target_frames * 160)
        if len(x) < min_samples:
            x = np.pad(x, (0, min_samples - len(x)), mode="constant")
        if self.is_3d:
            feed = {self.in_name: x[None, None, :]}
        else:
            feed = {self.in_name: x[None, :]}
        if self.mask_name is not None:
            feed[self.mask_name] = np.ones((1, len(x)), dtype=np.int64)
        feats = self.sess.run([self.out_name], feed)[0]  # (1, T_50hz, 768) or (1, 768, T_50hz)
        if feats.ndim == 3 and feats.shape[-1] != 768 and feats.shape[1] == 768:
            feats = np.transpose(feats, (0, 2, 1))
        # Upsample 50 Hz -> 100 Hz (RVC v2 standard)
        feats = np.repeat(feats, 2, axis=1)
        cur_t = feats.shape[1]
        if cur_t < target_frames:
            pad_t = target_frames - cur_t
            last = feats[:, -1:, :]
            feats = np.concatenate([feats, np.repeat(last, pad_t, axis=1)], axis=1)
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
    IN_SR = 48000
    PROC_SR = 16000
    SOLA_MS = 25
    SOLA_SEARCH_MS = 15

    def __init__(self, voice_id: str = "tsukuyomi", pitch: float = 11.0, block_ms: int = 360):
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self.voice_id = voice_id
        self.pitch = float(pitch)
        self.block_ms = int(block_ms)
        self.total_ms = 640  # Fixed 64-frame window keeps Radeon 780M DirectML fast (~327 ms, zero realloc!)
        self.extra_ms = max(160, self.total_ms - self.block_ms)

        self._contentvec = None
        self._rmvpe = None
        self._voice_model = None
        self._loaded_voice_id = None
        self._ready = False
        self._loading = False
        self._load_error = ""
        self._provider = "unloaded"
        self._infer_ms_ema = 0.0

        self._hp_sos = butter(2, 90.0, btype="highpass", fs=self.IN_SR, output="sos")
        self._hp_zi = np.zeros((self._hp_sos.shape[0], 2), dtype=np.float64)

        self._update_geometry_locked()

        # Non-blocking streaming worker state
        self._in_ring = np.zeros(self._total_samples_48k, dtype=np.float32)
        self._in_pending = np.empty(0, dtype=np.float32)
        self._in_cond = threading.Condition()
        self._job_queue = collections.deque(maxlen=3)
        self._out_fifo = np.empty(0, dtype=np.float32)
        self._out_lock = threading.Lock()
        self._sola_tail = np.zeros(self._sola_samples_48k, dtype=np.float32)
        self._worker_stop = False
        self._worker_thread = None

    def _update_geometry_locked(self):
        # Keep total window fixed at 640 ms (64 frames, exact multiple of 32) for fast DirectML
        self.block_ms = max(240, min(480, int(self.block_ms)))
        self.total_ms = 640 if self.block_ms <= 440 else 960
        self.extra_ms = self.total_ms - self.block_ms
        self._total_frames = self.total_ms // 10
        self._block_samples_48k = int(self.IN_SR * self.block_ms / 1000)
        self._total_samples_48k = int(self.IN_SR * self.total_ms / 1000)
        self._total_samples_16k = self._total_frames * 160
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

    def ensure_loaded(self, voice_id: str = None) -> bool:
        if not is_rvc_available():
            self._load_error = "Thiếu model RVC ONNX hoặc onnxruntime-directml"
            return False

        target_id = voice_id or self.voice_id
        with self._infer_lock:
            if self._ready and self._loaded_voice_id == target_id and self._voice_model is not None:
                return True
            self._loading = True
            self._load_error = ""
            try:
                if self._contentvec is None:
                    LOG.info("RVC: Dang nap ContentVec ONNX (DirectML)...")
                    self._contentvec = ContentVecOnnx(CONTENTVEC_PATH, prefer_dml=True)
                if self._rmvpe is None:
                    LOG.info("RVC: Dang nap RMVPE ONNX (DirectML)...")
                    self._rmvpe = RmvpeOnnx(RMVPE_PATH, prefer_dml=True)

                meta = self._find_voice_meta(target_id)
                if meta is None:
                    raise RuntimeError("Không tìm thấy file .onnx giọng nữ trong models/rvc/voices/")
                if self._voice_model is None or self._loaded_voice_id != meta["id"]:
                    LOG.info("RVC: Dang nap giong %s (%s)...", meta["label"], meta["filename"])
                    self._voice_model = RvcVoiceModelOnnx(
                        meta["path"], sample_rate=meta["sample_rate"], prefer_dml=True
                    )
                    self._loaded_voice_id = meta["id"]
                    self.voice_id = meta["id"]

                self._provider = self._voice_model.provider
                # Warmup DirectML shader cache once with exact streaming window size
                dummy = np.zeros(self._total_samples_16k, dtype=np.float32)
                self._infer_window_16k(dummy, self.pitch, update_metrics=False)
                self._ready = True
                self._ensure_worker_started()
                LOG.info("RVC san sang! voice=%s provider=%s window=%dms block=%dms", self.voice_id, self._provider, self.total_ms, self.block_ms)
                return True
            except Exception as exc:
                self._load_error = str(exc)
                LOG.error("RVC loi nap model: %s", exc)
                return False
            finally:
                self._loading = False

    def set_config(self, voice_id: str = None, pitch: float = None, block_ms: int = None):
        need_reload = False
        with self._lock:
            if voice_id is not None and voice_id != self._loaded_voice_id:
                self.voice_id = str(voice_id)
                need_reload = True
            if pitch is not None:
                self.pitch = max(-16.0, min(16.0, float(pitch)))
            if block_ms is not None:
                new_b = int(block_ms)
                if new_b != self.block_ms:
                    self.block_ms = new_b
                    old_total = self.total_ms
                    self._update_geometry_locked()
                    self._in_ring = np.zeros(self._total_samples_48k, dtype=np.float32)
                    self._sola_tail = np.zeros(self._sola_samples_48k, dtype=np.float32)
                    if self.total_ms != old_total and self._ready:
                        need_reload = False  # DirectML adapts cleanly on next frame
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
        with self._in_cond:
            self._job_queue.clear()
        with self._out_lock:
            self._out_fifo = np.empty(0, dtype=np.float32)

    def _post_process_48k(self, y: np.ndarray) -> np.ndarray:
        if len(y) == 0:
            return y
        y_hp, self._hp_zi = sosfilt(self._hp_sos, y.astype(np.float64, copy=False), zi=self._hp_zi)
        out = y_hp.astype(np.float32, copy=False)
        # Soft-knee limiter above 0.85
        abs_y = np.abs(out)
        over = abs_y > 0.85
        if np.any(over):
            out[over] = np.sign(out[over]) * (0.85 + 0.14 * np.tanh((abs_y[over] - 0.85) / 0.14))
        return np.clip(out, -0.99, 0.99)

    def _infer_window_16k(self, audio_16k: np.ndarray, pitch_shift: float, update_metrics: bool = True) -> np.ndarray:
        t0 = time.perf_counter()
        target_frames = max(10, int(round(len(audio_16k) / 160.0)))
        if len(audio_16k) != target_frames * 160:
            if len(audio_16k) < target_frames * 160:
                audio_16k = np.pad(audio_16k, (0, target_frames * 160 - len(audio_16k)), mode="constant")
            else:
                audio_16k = audio_16k[: target_frames * 160]

        feats = self._contentvec.extract_features(audio_16k, target_frames)
        f0_hz = self._rmvpe.extract_f0(audio_16k, target_frames, threshold=0.03)
        coarse, pitchf = f0_to_coarse_pitch(f0_hz, pitch_shift)
        raw_out = self._voice_model.infer(feats, coarse, pitchf, speaker_id=0)
        y_48k = _resample_audio(raw_out, self._voice_model.sample_rate, self.IN_SR)

        if update_metrics:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if self._infer_ms_ema <= 0.0:
                self._infer_ms_ema = elapsed_ms
            else:
                self._infer_ms_ema = 0.75 * self._infer_ms_ema + 0.25 * elapsed_ms
        return y_48k

    def _sola_append(self, y_win_48k: np.ndarray, block_len: int) -> np.ndarray:
        sola = self._sola_samples_48k
        search = self._sola_search_48k
        need = block_len + sola
        if len(y_win_48k) < need:
            y_win_48k = np.pad(y_win_48k, (need - len(y_win_48k), 0), mode="constant")

        # Align the tail window with previous SOLA overlap via cross-correlation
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
                    # Silence gate: skip GPU inference & smoothly decay tail
                    out_block = np.zeros(block_len, dtype=np.float32)
                    n_fo = min(len(self._sola_tail), block_len)
                    if n_fo > 0:
                        out_block[:n_fo] = self._sola_tail[:n_fo] * np.linspace(1.0, 0.0, n_fo, dtype=np.float32)
                    self._sola_tail.fill(0.0)
                else:
                    win_16k = _resample_audio(win_48k, self.IN_SR, self.PROC_SR)
                    with self._infer_lock:
                        if not self._ready or self._voice_model is None:
                            continue
                        y_48k = self._infer_window_16k(win_16k, pitch_val)
                    out_block = self._sola_append(y_48k, block_len)
                    out_block = self._post_process_48k(out_block)

                with self._out_lock:
                    if len(self._out_fifo) > self.IN_SR * 2:
                        self._out_fifo = self._out_fifo[-self.IN_SR :]
                    self._out_fifo = np.concatenate((self._out_fifo, out_block)) if len(self._out_fifo) > 0 else out_block
            except Exception as exc:
                LOG.warning("RVC worker loi suy luan: %s", exc)

    def process_streaming(self, mono_48k: np.ndarray) -> np.ndarray:
        if not self._ready:
            # Start lazy load in background without blocking TCP audio thread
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
                if b_len >= len(self._in_ring):
                    self._in_ring = new_block[-len(self._in_ring) :].copy()
                else:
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
        if mono_48k is None or len(mono_48k) == 0:
            return mono_48k
        if not self.ensure_loaded(self.voice_id):
            raise RuntimeError(self._load_error or "RVC chưa sẵn sàng")

        pitch_val = self.pitch if pitch_override is None else float(pitch_override)
        n_orig = len(mono_48k)
        audio_16k = _resample_audio(mono_48k, self.IN_SR, self.PROC_SR)

        # For clips <= 5s, run in one full pass for maximum Vietnamese tone & phase coherence
        max_chunk = self.PROC_SR * 5
        if len(audio_16k) <= max_chunk:
            pad_tail = 1600  # 100 ms tail pad avoids edge cutoff
            padded = np.pad(audio_16k, (0, pad_tail), mode="constant")
            with self._infer_lock:
                y_48k = self._infer_window_16k(padded, pitch_val, update_metrics=False)
            out = y_48k[:n_orig]
            if len(out) < n_orig:
                out = np.pad(out, (0, n_orig - len(out)), mode="constant")
        else:
            # Overlapping 3.0s windows with 0.5s crossfade for long files
            win_16k = self.PROC_SR * 3
            ov_16k = self.PROC_SR // 2
            step_16k = win_16k - ov_16k
            ov_48k = ov_16k * 3
            fade_in = np.linspace(0.0, 1.0, ov_48k, dtype=np.float32)
            fade_out = 1.0 - fade_in
            pieces = []
            prev_tail = None
            pos = 0
            while pos < len(audio_16k):
                chunk = audio_16k[pos : pos + win_16k]
                is_last = (pos + win_16k) >= len(audio_16k)
                if len(chunk) < win_16k and not is_last:
                    chunk = np.pad(chunk, (0, win_16k - len(chunk)), mode="constant")
                with self._infer_lock:
                    y_c = self._infer_window_16k(chunk, pitch_val, update_metrics=False)
                if prev_tail is None:
                    pieces.append(y_c[:-ov_48k] if not is_last and len(y_c) > ov_48k else y_c)
                else:
                    if len(y_c) >= ov_48k:
                        blended = prev_tail * fade_out + y_c[:ov_48k] * fade_in
                        body = y_c[ov_48k:-ov_48k] if not is_last and len(y_c) > 2 * ov_48k else y_c[ov_48k:]
                        pieces.append(blended)
                        if len(body) > 0:
                            pieces.append(body)
                if not is_last and len(y_c) > ov_48k:
                    prev_tail = y_c[-ov_48k:].copy()
                if is_last:
                    break
                pos += step_16k
            out = np.concatenate(pieces)[:n_orig]
            if len(out) < n_orig:
                out = np.pad(out, (0, n_orig - len(out)), mode="constant")

        # Gentle high-pass + peak limit (preserve offline amplitude nicely)
        hp_sos = butter(2, 90.0, btype="highpass", fs=self.IN_SR, output="sos")
        out = sosfilt(hp_sos, out.astype(np.float64)).astype(np.float32)
        abs_y = np.abs(out)
        over = abs_y > 0.88
        if np.any(over):
            out[over] = np.sign(out[over]) * (0.88 + 0.11 * np.tanh((abs_y[over] - 0.88) / 0.11))
        return np.clip(out, -0.99, 0.99)
