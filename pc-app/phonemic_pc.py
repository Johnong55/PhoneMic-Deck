import argparse
import collections
import ctypes
import ctypes.wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import logging.handlers
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import wave
import webbrowser
import winreg

import numpy as np
import pystray
import sounddevice as sd
from PIL import Image, ImageDraw

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)
from voice_changer import RealtimeVoiceChanger, VOICE_PRESETS, PRESET_ORDER, get_presets_list


BASE_DIR = os.path.dirname(APP_DIR)
SOUNDS_DIR = os.path.join(BASE_DIR, "sounds")
CUSTOM_SOUNDS_DIR = os.path.join(SOUNDS_DIR, "custom")
CATALOG_PATH = os.path.join(SOUNDS_DIR, "sounds_catalog.json")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LOG_PATH = os.path.join(APP_DIR, "phonemic_pc.log")
INSTALL_VBCABLE_BAT = os.path.join(BASE_DIR, "Install-VBCable.bat")

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "PhoneMicPC"
ANDROID_PKG = "com.phonemic.live"
ANDROID_ACTIVITY = "com.phonemic.live/.MainActivity"
DEFAULT_PORT = 27190
DEFAULT_CONTROL_PORT = 27191
TARGET_SR = 48000
CREATE_NO_WINDOW = 0x08000000

AB_BEFORE_PATH = os.path.join(APP_DIR, "ab_before.wav")
AB_AFTER_PATH = os.path.join(APP_DIR, "ab_after.wav")

DEFAULT_CONFIG = {
    "auto_start_phone": True,
    "monitor_speakers": False,
    "muted": False,
    "port": DEFAULT_PORT,
    "control_port": DEFAULT_CONTROL_PORT,
    "sfx_volume": 0.85,
    "monitor_sfx": True,
    "monitor_sfx_volume": 0.60,
    "monitor_device": "",
    "voice_preset": "vn_girl",
    "voice_engine": "rvc",
    "rvc_voice": "tsukuyomi",
    "rvc_pitch": 11.0,
    "rvc_block_ms": 220,
    "rvc_f0": "yin",
    "voice_pitch": 5.0,
    "voice_formant": 1.15,
    "voice_denoise": 0.35,
    "monitor_voice": False,
}


def save_wav_mono_48k(path: str, samples: np.ndarray, sr: int = TARGET_SR):
    pcm16 = np.clip(samples * 32767.0, -32768.0, 32767.0).astype("<i2")
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def setup_logging():
    logger = logging.getLogger("PhoneMicPC")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        fh = logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        logger.addHandler(fh)
        if sys.stdout is not None:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            logger.addHandler(sh)
    return logger


LOG = setup_logging()


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception as exc:
            LOG.warning("Khong doc duoc config.json (%s), dung mac dinh.", exc)
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception as exc:
        LOG.error("Loi luu config.json: %s", exc)


def get_pythonw_path():
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    pythonw = os.path.join(exe_dir, "pythonw.exe")
    if os.path.exists(pythonw):
        return pythonw
    return sys.executable


def is_autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(enabled: bool):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            cmd = f'"{get_pythonw_path()}" "{os.path.abspath(__file__)}"'
            winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
            LOG.info("Da bat tu khoi dong cung Windows: %s", cmd)
        else:
            try:
                winreg.DeleteValue(key, RUN_REG_NAME)
                LOG.info("Da tat tu khoi dong cung Windows.")
            except FileNotFoundError:
                pass


def find_adb_path():
    adb = shutil.which("adb")
    if adb and os.path.exists(adb):
        return adb
    candidate = os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Android",
        "Sdk",
        "platform-tools",
        "adb.exe",
    )
    if candidate and os.path.exists(candidate):
        return candidate
    return None


def find_ffmpeg_path():
    ff = shutil.which("ffmpeg")
    if ff and os.path.exists(ff):
        return ff
    candidate = os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Microsoft",
        "WinGet",
        "Links",
        "ffmpeg.exe",
    )
    if candidate and os.path.exists(candidate):
        return candidate
    return None


def run_adb(adb_path, args, timeout=6):
    if not adb_path:
        return -1, "", "adb.exe not found"
    try:
        proc = subprocess.run(
            [adb_path] + args,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return -1, "", str(exc)


def list_connected_devices(adb_path):
    rc, out, _ = run_adb(adb_path, ["devices", "-l"], timeout=5)
    if rc != 0:
        return []
    devices = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serial = parts[0]
            model = serial
            for tok in parts[2:]:
                if tok.startswith("model:"):
                    model = tok.split(":", 1)[1]
                    break
            devices.append((serial, model))
    return devices


def resample_mono(samples: np.ndarray, in_sr: int, out_sr: int) -> np.ndarray:
    if in_sr == out_sr or len(samples) <= 1:
        return samples.astype(np.float32, copy=False)
    out_len = max(1, int(round(len(samples) * out_sr / float(in_sr))))
    x_old = np.linspace(0.0, 1.0, len(samples), endpoint=False)
    x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def load_wav_mono_48k(path: str):
    with wave.open(path, "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    if sw == 2:
        arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 1:
        arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sw == 4:
        arr = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported sample width: {sw}")

    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1)

    if sr != TARGET_SR:
        arr = resample_mono(arr, sr, TARGET_SR)

    dur_ms = int(round(len(arr) * 1000.0 / TARGET_SR))
    return arr.astype(np.float32, copy=False), dur_ms


class SoundboardManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._pads = []
        self._by_id = {}
        self.ffmpeg_path = find_ffmpeg_path()
        os.makedirs(CUSTOM_SOUNDS_DIR, exist_ok=True)
        self.reload()

    def _convert_to_wav(self, src_path: str, dst_wav: str) -> bool:
        if not self.ffmpeg_path:
            self.ffmpeg_path = find_ffmpeg_path()
        if not self.ffmpeg_path:
            return False
        try:
            res = subprocess.run(
                [
                    self.ffmpeg_path,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    src_path,
                    "-ac",
                    "1",
                    "-ar",
                    str(TARGET_SR),
                    "-sample_fmt",
                    "s16",
                    "-af",
                    "loudnorm=I=-16:TP=-1.5:LRA=11",
                    dst_wav,
                ],
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=CREATE_NO_WINDOW,
            )
            return res.returncode == 0 and os.path.exists(dst_wav)
        except Exception as exc:
            LOG.warning("Chuyen doi audio that bai (%s): %s", src_path, exc)
            return False

    def reload(self):
        pads = []
        by_id = {}

        if os.path.exists(CATALOG_PATH):
            try:
                with open(CATALOG_PATH, "r", encoding="utf-8") as f:
                    catalog = json.load(f)
                for entry in catalog:
                    pad_id = entry["id"]
                    cat = entry.get("category", "memes")
                    wav_path = os.path.join(SOUNDS_DIR, cat, f"{pad_id}.wav")
                    if not os.path.exists(wav_path):
                        continue
                    try:
                        samples, dur_ms = load_wav_mono_48k(wav_path)
                        item = {
                            "id": pad_id,
                            "title": entry.get("title", pad_id),
                            "subtitle": entry.get("subtitle", ""),
                            "category": cat,
                            "color": entry.get("color", "#0EA5E9"),
                            "duration_ms": dur_ms,
                            "samples": samples,
                        }
                        pads.append(item)
                        by_id[pad_id] = item
                    except Exception as exc:
                        LOG.warning("Loi nap sound %s: %s", wav_path, exc)
            except Exception as exc:
                LOG.error("Loi doc sounds_catalog.json: %s", exc)

        # Scan sounds/custom for custom .wav / .mp3 / .ogg files
        if os.path.isdir(CUSTOM_SOUNDS_DIR):
            files = sorted(os.listdir(CUSTOM_SOUNDS_DIR))
            for fname in files:
                lower = fname.lower()
                full = os.path.join(CUSTOM_SOUNDS_DIR, fname)
                if not os.path.isfile(full):
                    continue
                stem, ext = os.path.splitext(fname)
                if ext.lower() in (".mp3", ".ogg", ".m4a", ".flac"):
                    wav_target = os.path.join(CUSTOM_SOUNDS_DIR, f"{stem}.wav")
                    if not os.path.exists(wav_target):
                        self._convert_to_wav(full, wav_target)
                    continue
                if ext.lower() != ".wav":
                    continue

                slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_").lower() or "sound"
                pad_id = f"custom_{slug}"
                if pad_id in by_id:
                    continue
                try:
                    samples, dur_ms = load_wav_mono_48k(full)
                    item = {
                        "id": pad_id,
                        "title": stem[:24],
                        "subtitle": "Custom",
                        "category": "custom",
                        "color": "#14B8A6",
                        "duration_ms": dur_ms,
                        "samples": samples,
                    }
                    pads.append(item)
                    by_id[pad_id] = item
                except Exception as exc:
                    LOG.warning("Loi nap custom wav %s: %s", full, exc)

        with self._lock:
            self._pads = pads
            self._by_id = by_id
        LOG.info("Soundboard da nap %d am thanh.", len(pads))
        return len(pads)

    def get_metadata_list(self):
        with self._lock:
            return [
                {
                    "id": p["id"],
                    "title": p["title"],
                    "subtitle": p["subtitle"],
                    "category": p["category"],
                    "color": p["color"],
                    "duration_ms": p["duration_ms"],
                }
                for p in self._pads
            ]

    def get_samples(self, pad_id: str):
        with self._lock:
            p = self._by_id.get(pad_id)
            return p["samples"] if p is not None else None

    def save_uploaded_sound(self, filename: str, raw_bytes: bytes):
        os.makedirs(CUSTOM_SOUNDS_DIR, exist_ok=True)
        base = os.path.basename(filename or "custom.wav")
        stem, ext = os.path.splitext(base)
        safe_stem = re.sub(r"[^a-zA-Z0-9 _.-]+", "_", stem).strip() or f"sound_{int(time.time())}"
        ext_l = ext.lower()
        if ext_l not in (".wav", ".mp3", ".ogg", ".m4a", ".flac"):
            raise ValueError("Chỉ hỗ trợ file .wav, .mp3, .ogg, .m4a, .flac")

        saved_path = os.path.join(CUSTOM_SOUNDS_DIR, safe_stem + ext_l)
        with open(saved_path, "wb") as f:
            f.write(raw_bytes)

        if ext_l != ".wav":
            wav_path = os.path.join(CUSTOM_SOUNDS_DIR, safe_stem + ".wav")
            if not self._convert_to_wav(saved_path, wav_path):
                raise RuntimeError("Không thể chuyển đổi file âm thanh bằng ffmpeg")
        self.reload()
        return safe_stem


def find_output_devices(monitor_speakers: bool):
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception as exc:
        LOG.error("Loi truy van thiet bi am thanh: %s", exc)
        return [], "none", "Không truy vấn được thiết bị âm thanh"

    api_priority = {
        "Windows DirectSound": 0,
        "MME": 1,
        "Windows WASAPI": 2,
    }

    cable_candidates = []
    for idx, dev in enumerate(devices):
        name = dev.get("name", "")
        if dev.get("max_output_channels", 0) > 0 and "cable input" in name.lower():
            api_name = hostapis[dev["hostapi"]]["name"]
            prio = api_priority.get(api_name, 3)
            cable_candidates.append((prio, idx, api_name, f"{dev['name']} ({api_name})"))

    if cable_candidates:
        cable_candidates.sort(key=lambda item: item[0])
        candidates = [(idx, api_name, label) for _, idx, api_name, label in cable_candidates]
        return candidates, "vbcable", candidates[0][2]

    if monitor_speakers:
        try:
            default_out = sd.default.device[1]
            if default_out is not None and default_out >= 0:
                dev = devices[default_out]
                api_name = hostapis[dev["hostapi"]]["name"]
                label = f"{dev['name']} ({api_name}) [Monitor]"
                return [(default_out, api_name, label)], "speaker", label
        except Exception:
            pass

    return [], "discard", "Chưa cài VB-Cable (đang giữ im lặng tránh hú loa)"


def _matches_audio_name(dev_name: str, target: str) -> bool:
    a = (dev_name or "").strip().lower()
    b = (target or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 12 and len(b) >= 12:
        if a.startswith(b) or b.startswith(a):
            return True
    return False


def get_windows_default_output_sig():
    """Read live Windows default multimedia output device name & count via WinMM."""
    try:
        winmm = ctypes.windll.winmm
        WAVE_MAPPER = 0xFFFFFFFF
        DRVM_MAPPER_PREFERRED_GET = 0x2015

        class WAVEOUTCAPSW(ctypes.Structure):
            _fields_ = [
                ("wMid", ctypes.wintypes.WORD),
                ("wPid", ctypes.wintypes.WORD),
                ("vDriverVersion", ctypes.wintypes.UINT),
                ("szPname", ctypes.wintypes.WCHAR * 32),
                ("dwFormats", ctypes.wintypes.DWORD),
                ("wChannels", ctypes.wintypes.WORD),
                ("wReserved1", ctypes.wintypes.WORD),
                ("dwSupport", ctypes.wintypes.DWORD),
            ]

        dev_id = ctypes.wintypes.DWORD(0)
        flags = ctypes.wintypes.DWORD(0)
        res = winmm.waveOutMessage(
            ctypes.wintypes.HANDLE(WAVE_MAPPER),
            DRVM_MAPPER_PREFERRED_GET,
            ctypes.byref(dev_id),
            ctypes.byref(flags),
        )
        num_devs = int(winmm.waveOutGetNumDevs())
        if res != 0 or dev_id.value == WAVE_MAPPER:
            return ("", num_devs)
        caps = WAVEOUTCAPSW()
        if winmm.waveOutGetDevCapsW(dev_id.value, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            return (caps.szPname.strip(), num_devs)
        return ("", num_devs)
    except Exception:
        return ("", 0)


def list_monitor_output_names():
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return []

    api_priority = {"Windows DirectSound": 0, "Windows WASAPI": 1, "MME": 2}
    rows = []
    for dev in devices:
        if dev.get("max_output_channels", 0) <= 0:
            continue
        name = (dev.get("name") or "").strip()
        nl = name.lower()
        if not name or "cable" in nl:
            continue
        if "primary sound driver" in nl or "microsoft sound mapper" in nl:
            continue
        api_name = hostapis[dev["hostapi"]]["name"]
        if api_name not in api_priority:
            continue
        rows.append((api_priority[api_name], name))

    rows.sort(key=lambda x: x[0])
    seen_prefixes = set()
    result = []
    for _, name in rows:
        key = name.lower()[:31]
        if key in seen_prefixes:
            continue
        seen_prefixes.add(key)
        result.append(name)
    return result


def find_local_monitor_devices(preferred_name: str = ""):
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return []

    api_priority = {"Windows DirectSound": 0, "Windows WASAPI": 1, "MME": 2}
    non_cable = []
    for idx, dev in enumerate(devices):
        if dev.get("max_output_channels", 0) <= 0:
            continue
        name = (dev.get("name") or "").strip()
        nl = name.lower()
        if "cable" in nl:
            continue
        api_name = hostapis[dev["hostapi"]]["name"]
        if api_name not in api_priority:
            continue
        non_cable.append((api_priority[api_name], idx, api_name, name))
    non_cable.sort(key=lambda x: (x[0], x[1]))

    candidates = []
    seen = set()

    def _add(idx, api_name, name):
        if idx not in seen:
            seen.add(idx)
            candidates.append((idx, api_name, name))

    pref = (preferred_name or "").strip()
    if pref and pref.lower() != "auto":
        for _, idx, api_name, name in non_cable:
            if _matches_audio_name(name, pref):
                _add(idx, api_name, name)

    win_def_name, _ = get_windows_default_output_sig()
    if win_def_name and "cable" not in win_def_name.lower():
        for _, idx, api_name, name in non_cable:
            if _matches_audio_name(name, win_def_name):
                _add(idx, api_name, name)

    try:
        default_out = sd.default.device[1]
        if default_out is not None and default_out >= 0:
            dev = devices[default_out]
            name = (dev.get("name") or "").strip()
            if dev.get("max_output_channels", 0) > 0 and "cable" not in name.lower():
                api_name = hostapis[dev["hostapi"]]["name"]
                _add(default_out, api_name, name)
    except Exception:
        pass

    for _, idx, api_name, name in non_cable:
        nl = name.lower()
        if "primary sound driver" in nl or "microsoft sound mapper" in nl:
            _add(idx, api_name, name)

    for _, idx, api_name, name in non_cable:
        _add(idx, api_name, name)

    return candidates


class _ActiveVoice:
    __slots__ = ("pad_id", "samples", "pos")

    def __init__(self, pad_id: str, samples: np.ndarray):
        self.pad_id = pad_id
        self.samples = samples
        self.pos = 0


class AudioOutputEngine:
    def __init__(
        self,
        soundboard: SoundboardManager,
        monitor_speakers=False,
        muted=False,
        sfx_volume=0.85,
        monitor_sfx=True,
        monitor_sfx_volume=0.60,
        monitor_device_name="",
        voice_preset="vn_girl",
        voice_engine="rvc",
        rvc_voice="tsukuyomi",
        rvc_pitch=11.0,
        rvc_block_ms=220,
        rvc_f0="yin",
        voice_pitch=None,
        voice_formant=None,
        voice_denoise=None,
        monitor_voice=False,
    ):
        self.soundboard = soundboard
        self.voice_changer = RealtimeVoiceChanger(
            preset=voice_preset,
            pitch=voice_pitch if voice_preset == "custom" else None,
            formant=voice_formant if voice_preset == "custom" else None,
            denoise=voice_denoise,
            engine_mode=voice_engine,
            rvc_voice=rvc_voice,
            rvc_pitch=rvc_pitch,
            rvc_block_ms=rvc_block_ms,
            rvc_f0=rvc_f0,
        )
        self._lock = threading.Lock()
        self._sfx_lock = threading.Lock()
        self._queue = collections.deque(maxlen=35)
        self._residual = np.empty(0, dtype=np.float32)
        self._mic_primed = False
        self._mic_need_fadein = False

        self._mon_voice_queue = collections.deque(maxlen=35)
        self._mon_voice_residual = np.empty(0, dtype=np.float32)
        self._mon_primed = False
        self._mon_need_fadein = False

        self._stream = None
        self._in_sr = TARGET_SR
        self._out_sr = TARGET_SR
        self._out_channels = 2
        self._device_idx = None
        self._candidates = []

        self._mon_stream = None
        self._mon_sr = TARGET_SR
        self._mon_channels = 2
        self._mon_candidates = []

        self._mic_voices = []
        self._mon_voices = []

        self.output_mode = "discard"
        self.output_label = "Chưa khởi tạo"
        self.monitor_speakers = monitor_speakers
        self.muted = muted
        self.phone_streaming = False
        self.sfx_volume = float(sfx_volume)
        self.monitor_sfx = bool(monitor_sfx)
        self.monitor_sfx_volume = float(monitor_sfx_volume)
        self.monitor_voice = bool(monitor_voice)
        self.monitor_device_name = "" if (not monitor_device_name or str(monitor_device_name).lower() == "auto") else str(monitor_device_name)
        self.monitor_output_label = "Chưa mở"
        self._mon_device_list = []
        self._last_win_default_sig = get_windows_default_output_sig()
        self.refresh_devices()

    def refresh_devices(self, reinit_portaudio=False):
        with self._lock:
            self._close_stream_locked()
            self._close_monitor_stream_locked()
            if reinit_portaudio:
                try:
                    sd._terminate()
                    sd._initialize()
                except Exception as exc:
                    LOG.warning("Khong the re-init PortAudio: %s", exc)
            candidates, mode, label = find_output_devices(self.monitor_speakers)
            self._candidates = candidates
            self._device_idx = candidates[0][0] if candidates else None
            self.output_mode = mode
            self.output_label = label
            self._mon_candidates = find_local_monitor_devices(self.monitor_device_name)
            self._mon_device_list = list_monitor_output_names()
            self._last_win_default_sig = get_windows_default_output_sig()
            if not (self.monitor_sfx or self.monitor_voice):
                self.monitor_output_label = "Đang tắt"
            LOG.info("Thiet bi dau ra am thanh: [%s] %s", mode, label)

        if self.output_mode == "vbcable" or self.phone_streaming:
            self.ensure_primary_stream(TARGET_SR)
        if self.monitor_sfx or self.monitor_voice:
            self.ensure_monitor_stream()

    def set_monitor_device(self, device_name: str):
        val = (device_name or "").strip()
        self.monitor_device_name = "" if (not val or val.lower() == "auto") else val
        self.refresh_devices(reinit_portaudio=True)

    def get_monitor_devices_list(self):
        return list(self._mon_device_list)

    def check_default_output_changed(self) -> bool:
        sig = get_windows_default_output_sig()
        if sig[0] and sig != self._last_win_default_sig:
            self._last_win_default_sig = sig
            LOG.info("Phat hien thay doi thiet bi am thanh Windows (%s, devs=%d) -> lam moi Monitor...", sig[0], sig[1])
            self.refresh_devices(reinit_portaudio=True)
            return True
        return False

    def set_monitor_speakers(self, enabled: bool):
        self.monitor_speakers = enabled
        self.refresh_devices(reinit_portaudio=False)

    def set_muted(self, muted: bool):
        self.muted = muted

    def set_sfx_volume(self, vol: float):
        self.sfx_volume = max(0.0, min(1.5, float(vol)))

    def set_monitor_sfx(self, enabled: bool):
        self.monitor_sfx = bool(enabled)
        if self.monitor_sfx:
            self.ensure_monitor_stream()
        else:
            with self._sfx_lock:
                self._mon_voices.clear()
            if not self.monitor_voice:
                with self._lock:
                    self._close_monitor_stream_locked()

    def set_monitor_voice(self, enabled: bool):
        self.monitor_voice = bool(enabled)
        if self.monitor_voice:
            self.ensure_monitor_stream()
        else:
            self._mon_voice_queue.clear()
            self._mon_voice_residual = np.empty(0, dtype=np.float32)
            if not self.monitor_sfx:
                with self._lock:
                    self._close_monitor_stream_locked()

    def set_monitor_sfx_volume(self, vol: float):
        self.monitor_sfx_volume = max(0.0, min(1.5, float(vol)))

    def _open_stream_from_candidates(self, candidates, preferred_sr, callback):
        for dev_idx, api_name, label in candidates:
            try:
                dev_info = sd.query_devices(dev_idx)
            except Exception:
                continue

            max_ch = int(dev_info.get("max_output_channels", 2))
            out_channels = 2 if max_ch >= 2 else 1

            candidate_rates = [preferred_sr]
            dev_default_sr = int(round(dev_info.get("default_samplerate", TARGET_SR)))
            if dev_default_sr not in candidate_rates:
                candidate_rates.append(dev_default_sr)
            if 44100 not in candidate_rates:
                candidate_rates.append(44100)

            extra = sd.WasapiSettings(auto_convert=True) if "WASAPI" in api_name else None

            for sr in candidate_rates:
                stream = None
                try:
                    stream = sd.OutputStream(
                        device=dev_idx,
                        samplerate=sr,
                        channels=out_channels,
                        dtype="float32",
                        blocksize=0,
                        latency=0.025,
                        extra_settings=extra,
                        callback=callback,
                    )
                    stream.start()
                    return stream, dev_idx, api_name, label, sr, out_channels
                except Exception as exc:
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                    LOG.warning("Thu mo OutputStream device=%s (%s) sr=%d that bai: %s", dev_idx, api_name, sr, exc)
        return None

    def ensure_primary_stream(self, in_sample_rate: int = TARGET_SR):
        with self._lock:
            self._in_sr = in_sample_rate
            if self._stream is not None:
                return True
            if not self._candidates:
                return False
            res = self._open_stream_from_candidates(self._candidates, in_sample_rate, self._mic_output_callback)
            if res is None:
                LOG.error("Khong mo duoc OutputStream chinh.")
                return False
            stream, dev_idx, api_name, label, sr, out_ch = res
            self._stream = stream
            self._device_idx = dev_idx
            self._out_sr = sr
            self._out_channels = out_ch
            self.output_label = label
            LOG.info("Mo OutputStream chinh thanh cong: device=%s (%s) sr=%d ch=%d", dev_idx, api_name, sr, out_ch)
            return True

    def ensure_monitor_stream(self):
        with self._lock:
            if not (self.monitor_sfx or self.monitor_voice):
                return False
            if self._mon_stream is not None:
                return True
            if not self._mon_candidates:
                return False
            res = self._open_stream_from_candidates(self._mon_candidates, TARGET_SR, self._mon_output_callback)
            if res is None:
                LOG.warning("Khong mo duoc loa Monitor SFX.")
                return False
            stream, dev_idx, api_name, label, sr, out_ch = res
            self._mon_stream = stream
            self._mon_sr = sr
            self._mon_channels = out_ch
            self.monitor_output_label = f"{label} ({api_name})"
            LOG.info("Mo Monitor SFX thanh cong: device=%s [%s] (%s) sr=%d ch=%d", dev_idx, label, api_name, sr, out_ch)
            return True

    def start_phone_stream(self, in_sample_rate: int):
        with self._lock:
            self._in_sr = in_sample_rate
            self._queue.clear()
            self._residual = np.empty(0, dtype=np.float32)
            self.phone_streaming = True
        self.ensure_primary_stream(in_sample_rate)

    def stop_phone_stream(self):
        with self._lock:
            self.phone_streaming = False
            self._queue.clear()
            self._residual = np.empty(0, dtype=np.float32)
            # Keep CABLE Input stream open so Soundboard SFX stays instant!
            if self.output_mode != "vbcable":
                self._close_stream_locked()

    def stop_all_streams(self):
        with self._lock:
            self.phone_streaming = False
            self._queue.clear()
            self._residual = np.empty(0, dtype=np.float32)
            self._close_stream_locked()
            self._close_monitor_stream_locked()
        with self._sfx_lock:
            self._mic_voices.clear()
            self._mon_voices.clear()

    def _close_stream_locked(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _close_monitor_stream_locked(self):
        if self._mon_stream is not None:
            try:
                self._mon_stream.stop()
                self._mon_stream.close()
            except Exception:
                pass
            self._mon_stream = None
        self.monitor_output_label = "Đang tắt"

    def play_sfx(self, pad_id: str) -> bool:
        samples = self.soundboard.get_samples(pad_id)
        if samples is None:
            return False

        if self.output_mode == "vbcable" or self.monitor_speakers:
            self.ensure_primary_stream(self._in_sr)
        if self.monitor_sfx:
            self.ensure_monitor_stream()

        mic_samples = resample_mono(samples, TARGET_SR, self._out_sr) if self._out_sr != TARGET_SR else samples
        mon_samples = resample_mono(samples, TARGET_SR, self._mon_sr) if self._mon_sr != TARGET_SR else samples

        with self._sfx_lock:
            if len(self._mic_voices) >= 8:
                self._mic_voices.pop(0)
            self._mic_voices.append(_ActiveVoice(pad_id, mic_samples))
            if self.monitor_sfx and self._mon_stream is not None:
                if len(self._mon_voices) >= 8:
                    self._mon_voices.pop(0)
                self._mon_voices.append(_ActiveVoice(pad_id, mon_samples))
        LOG.info("Phat SFX: %s", pad_id)
        return True

    def stop_all_sfx(self):
        with self._sfx_lock:
            self._mic_voices.clear()
            self._mon_voices.clear()
        LOG.info("Da dung tat ca SFX.")

    def get_playing_ids(self):
        with self._sfx_lock:
            return list(dict.fromkeys(v.pad_id for v in self._mic_voices))

    def push_pcm_float(self, mono_samples: np.ndarray, in_sr: int):
        if in_sr != TARGET_SR and len(mono_samples) > 1:
            mono_48k = resample_mono(mono_samples, in_sr, TARGET_SR)
        else:
            mono_48k = mono_samples

        processed_48k = self.voice_changer.process(mono_48k)

        if self._stream is not None:
            out_chunk = resample_mono(processed_48k, TARGET_SR, self._out_sr) if self._out_sr != TARGET_SR else processed_48k
            self._queue.append(out_chunk)

        if self.monitor_voice and self._mon_stream is not None and not self.muted:
            mon_chunk = resample_mono(processed_48k, TARGET_SR, self._mon_sr) if self._mon_sr != TARGET_SR else processed_48k
            self._mon_voice_queue.append(mon_chunk)

    def _mix_voices_locked(self, voices_list, frames: int, gain: float) -> np.ndarray:
        if not voices_list:
            return None
        mix = np.zeros(frames, dtype=np.float32)
        alive = []
        for v in voices_list:
            rem = len(v.samples) - v.pos
            if rem <= 0:
                continue
            take = frames if rem >= frames else rem
            mix[:take] += v.samples[v.pos : v.pos + take] * gain
            v.pos += take
            if v.pos < len(v.samples):
                alive.append(v)
        voices_list[:] = alive
        return mix

    def _mic_output_callback(self, outdata, frames, time_info, status):
        if self.muted or not self.phone_streaming:
            mic_mono = np.zeros(frames, dtype=np.float32)
            while self._queue:
                self._queue.popleft()
            self._residual = np.empty(0, dtype=np.float32)
            self._mic_primed = False
            self._mic_need_fadein = True
        else:
            if not self._mic_primed:
                if len(self._queue) >= 2:
                    self._mic_primed = True
                else:
                    mic_mono = np.zeros(frames, dtype=np.float32)
                    self._mic_need_fadein = True
                    with self._sfx_lock:
                        sfx_mono = self._mix_voices_locked(self._mic_voices, frames, self.sfx_volume)
                    total = np.clip(sfx_mono, -1.0, 1.0) if sfx_mono is not None else mic_mono
                    if self._out_channels == 1:
                        outdata[:, 0] = total
                    else:
                        outdata[:, :] = total[:, None]
                    return

            buf = self._residual
            while len(buf) < frames and self._queue:
                chunk = self._queue.popleft()
                buf = chunk if len(buf) == 0 else np.concatenate((buf, chunk))

            if len(buf) >= frames:
                mic_mono = buf[:frames].copy()
                self._residual = buf[frames:]
                if self._mic_need_fadein:
                    n_fi = min(64, len(mic_mono))
                    mic_mono[:n_fi] *= np.linspace(0.0, 1.0, n_fi, dtype=np.float32)
                    self._mic_need_fadein = False
            else:
                mic_mono = np.zeros(frames, dtype=np.float32)
                if len(buf) > 0:
                    tail = buf.copy()
                    n_fo = min(64, len(tail))
                    tail[-n_fo:] *= np.linspace(1.0, 0.0, n_fo, dtype=np.float32)
                    mic_mono[: len(tail)] = tail
                self._residual = np.empty(0, dtype=np.float32)
                self._mic_primed = False
                self._mic_need_fadein = True

        with self._sfx_lock:
            sfx_mono = self._mix_voices_locked(self._mic_voices, frames, self.sfx_volume)

        if sfx_mono is not None:
            total = np.clip(mic_mono + sfx_mono, -1.0, 1.0)
        else:
            total = mic_mono

        if self._out_channels == 1:
            outdata[:, 0] = total
        else:
            outdata[:, :] = total[:, None]

    def _mon_output_callback(self, outdata, frames, time_info, status):
        total = np.zeros(frames, dtype=np.float32)

        if self.monitor_voice and self.phone_streaming and not self.muted:
            if not self._mon_primed:
                if len(self._mon_voice_queue) >= 2:
                    self._mon_primed = True
                else:
                    self._mon_need_fadein = True
            if self._mon_primed:
                buf = self._mon_voice_residual
                while len(buf) < frames and self._mon_voice_queue:
                    chunk = self._mon_voice_queue.popleft()
                    buf = chunk if len(buf) == 0 else np.concatenate((buf, chunk))
                if len(buf) >= frames:
                    seg = buf[:frames].copy()
                    self._mon_voice_residual = buf[frames:]
                    if self._mon_need_fadein:
                        n_fi = min(64, len(seg))
                        seg[:n_fi] *= np.linspace(0.0, 1.0, n_fi, dtype=np.float32)
                        self._mon_need_fadein = False
                    total += seg
                else:
                    if len(buf) > 0:
                        tail = buf.copy()
                        n_fo = min(64, len(tail))
                        tail[-n_fo:] *= np.linspace(1.0, 0.0, n_fo, dtype=np.float32)
                        total[: len(tail)] += tail
                    self._mon_voice_residual = np.empty(0, dtype=np.float32)
                    self._mon_primed = False
                    self._mon_need_fadein = True
        else:
            while self._mon_voice_queue:
                self._mon_voice_queue.popleft()
            self._mon_voice_residual = np.empty(0, dtype=np.float32)
            self._mon_primed = False
            self._mon_need_fadein = True

        if self.monitor_sfx:
            with self._sfx_lock:
                sfx_mono = self._mix_voices_locked(self._mon_voices, frames, self.monitor_sfx_volume)
            if sfx_mono is not None:
                total += sfx_mono

        total = np.clip(total, -1.0, 1.0)
        if self._mon_channels == 1:
            outdata[:, 0] = total
        else:
            outdata[:, :] = total[:, None]


WEB_DECK_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PhoneMic Deck — Stream Deck & Live Mic</title>
<style>
  :root {
    --bg: #000000;
    --card: #0d0d0d;
    --border: #3a3a3a;
    --ink: #ffffff;
    --muted: #9a9a9a;
    --inv-bg: #ffffff;
    --inv-ink: #000000;
  }
  body.light {
    --bg: #ffffff;
    --card: #f8f8f8;
    --border: #c8c8c8;
    --ink: #000000;
    --muted: #555555;
    --inv-bg: #000000;
    --inv-ink: #ffffff;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--ink); }
  .wrap { max-width: 1080px; margin: 0 auto; padding: 16px; }
  .topbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px 16px; margin-bottom: 12px; }
  .title { font-size: 18px; font-weight: 800; display: flex; align-items: center; gap: 10px; }
  .pill { font-size: 11px; font-weight: 700; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); background: var(--bg); color: var(--muted); }
  .pill.live { background: var(--inv-bg); color: var(--inv-ink); border-color: var(--inv-bg); }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  button, .upload-btn { border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; font-weight: 700; font-size: 12px; cursor: pointer; color: var(--ink); background: var(--card); transition: transform .08s; }
  button:active { transform: scale(0.96); }
  button.inv { background: var(--inv-bg); color: var(--inv-ink); border-color: var(--inv-bg); }
  select { background: var(--bg); color: var(--ink); border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-size: 12px; font-weight: 600; max-width: 280px; }
  .bar { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; justify-content: space-between; background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 10px 14px; margin-bottom: 14px; font-size: 13px; color: var(--ink); }
  .section-title { font-size: 11px; font-weight: 800; letter-spacing: 0.08em; color: var(--muted); border-bottom: 1px solid var(--border); padding-bottom: 5px; margin: 16px 0 10px; text-transform: uppercase; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 10px; }
  .pad { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px 11px; min-height: 82px; text-align: left; display: flex; flex-direction: column; justify-content: space-between; color: var(--ink); }
  .pad .ptitle { font-size: 14px; font-weight: 800; color: var(--ink); }
  .pad .psub { font-size: 11px; color: var(--muted); margin-top: 4px; }
  .pad .pdur { font-size: 10px; color: var(--muted); margin-top: 6px; }
  .pad.playing { background: var(--inv-bg); border-color: var(--inv-bg); }
  .pad.playing .ptitle, .pad.playing .psub, .pad.playing .pdur { color: var(--inv-ink); }
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="title">
      <span>PhoneMic Deck</span>
      <span id="statusPill" class="pill">Đang tải...</span>
    </div>
    <div class="controls">
      <button class="inv" onclick="stopAll()">STOP ALL SFX</button>
      <button onclick="toggleTheme()">◐ Đen / Trắng</button>
      <label class="upload-btn">
        + Upload MP3/WAV
        <input id="uploadInput" type="file" accept=".wav,.mp3,.ogg,.m4a,.flac" style="display:none" onchange="uploadFile(this)" />
      </label>
      <button onclick="reloadSounds()">↻ Tải lại</button>
    </div>
  </div>

  <div class="bar">
    <label>Âm lượng SFX (Mic): <input id="sfxVol" type="range" min="0" max="150" value="85" oninput="pushSettings()" /> <span id="sfxVolTxt">85%</span></label>
    <label><input id="monChk" type="checkbox" checked onchange="pushSettings()" /> Nghe SFX trên tai nghe PC</label>
    <label>Tai nghe / Loa Monitor: <select id="monDevSel" onchange="pushMonitorDevice()"></select></label>
    <button onclick="refreshAudioDevices()">↻ Quét thiết bị</button>
    <span id="monActiveTxt" style="font-size:11px;color:var(--muted)"></span>
  </div>

  <div class="section-title">VOICE CHANGER (ĐỔI GIỌNG LIVE — TIẾNG VIỆT)</div>
  <div class="bar" style="margin-bottom:10px">
    <div class="controls">
      <button id="engRvcBtn" class="inv" onclick="setVoiceEngine('rvc')">AI RVC LOCAL (GPU 780M)</button>
      <button id="engDspBtn" onclick="setVoiceEngine('dsp')">DSP Nhanh (Praat)</button>
    </div>
    <span id="rvcStatusTxt" style="font-size:11px;color:var(--muted)">Đang kiểm tra RVC...</span>
  </div>
  <div id="voiceGrid" class="grid" style="margin-bottom:10px"></div>
  <div id="rvcControlsBar" class="bar">
    <label>Giọng AI: <select id="rvcVoiceSel" onchange="pushRvcParams()"></select></label>
    <label>RVC Pitch: <input id="rvcPitchSlider" type="range" min="-12" max="16" step="0.5" value="11" oninput="pushRvcParams()" /> <span id="rvcPitchTxt">+11.0st</span></label>
    <label>Khối xử lý:
      <select id="rvcBlockSel" onchange="pushRvcParams()">
        <option value="160">160 ms (Siêu nhanh)</option>
        <option value="200">200 ms (Cân bằng)</option>
        <option value="220">220 ms (Mượt - 780M)</option>
        <option value="240">240 ms (Ổn định)</option>
      </select>
    </label>
    <label>Dò F0:
      <select id="rvcF0Sel" onchange="pushRvcParams()">
        <option value="yin">YIN Siêu nhanh (~1ms)</option>
        <option value="rmvpe">RMVPE Chính xác</option>
      </select>
    </label>
    <label>Khử ồn: <input id="rvcDenoiseSlider" type="range" min="0" max="100" step="5" value="35" oninput="pushRvcDenoise()" /> <span id="rvcDenoiseTxt">35%</span></label>
    <label><input id="monVoiceChkRvc" type="checkbox" onchange="pushVoiceMonitor(this.checked)" /> Nghe thử giọng đã đổi</label>
  </div>
  <div id="dspControlsBar" class="bar" style="display:none">
    <label>Pitch (+3..+8): <input id="pitchSlider" type="range" min="3" max="8" step="0.5" value="5" oninput="pushVoiceCustom()" /> <span id="pitchTxt">+5.0st</span></label>
    <label>Formant (1.10–1.20): <input id="formantSlider" type="range" min="1.10" max="1.20" step="0.01" value="1.15" oninput="pushVoiceCustom()" /> <span id="formantTxt">1.15x</span></label>
    <label>Khử ồn: <input id="denoiseSlider" type="range" min="0" max="100" step="5" value="35" oninput="pushVoiceCustom()" /> <span id="denoiseTxt">35%</span></label>
    <label><input id="monVoiceChk" type="checkbox" onchange="pushVoiceMonitor(this.checked)" /> Nghe thử giọng đã đổi</label>
  </div>

  <div class="section-title">SO SÁNH TRƯỚC / SAU (A/B TEST CÙNG 1 BẢN GHI)</div>
  <div class="bar" style="flex-direction:column;align-items:stretch;gap:10px">
    <div style="font-size:12px;color:var(--muted)">
      Câu thử gợi ý: <b>"Ba bà bán bả bạn bã"</b> • <b>"Mẹ đã ngủ rồi à?"</b> • <b>"Sáng sớm sương xuống se se lạnh"</b>
    </div>
    <div class="controls">
      <button id="abRecBtn" class="inv" onclick="abToggleRec()">● Ghi âm mẫu từ Mic ĐT</button>
      <button onclick="abReprocess()">↻ Xử lý lại với thông số hiện tại</button>
      <label class="upload-btn">+ Upload WAV mẫu<input type="file" accept=".wav" style="display:none" onchange="abUploadWav(this)" /></label>
      <span id="abStatus" style="font-size:12px;color:var(--muted)">Chưa có bản ghi mẫu</span>
    </div>
    <div id="abPlayers" style="display:none;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px">
      <div>
        <div style="font-size:11px;font-weight:800;color:var(--muted);margin-bottom:4px">TRƯỚC (GIỌNG GỐC)</div>
        <audio id="abBeforeAudio" controls style="width:100%"></audio>
      </div>
      <div>
        <div style="font-size:11px;font-weight:800;color:var(--muted);margin-bottom:4px">SAU (ĐÃ ĐỔI GIỌNG)</div>
        <audio id="abAfterAudio" controls style="width:100%"></audio>
      </div>
    </div>
  </div>

  <div id="sections"></div>
</div>
<script>
let stateData = null;
let voiceDragTimer = null;
let lastMonOptsSig = '';
let lastRvcOptsSig = '';
if (localStorage.getItem('pm_light') === '1') {
  document.body.classList.add('light');
}

function toggleTheme() {
  const isLight = document.body.classList.toggle('light');
  localStorage.setItem('pm_light', isLight ? '1' : '0');
}

async function fetchState() {
  try {
    const r = await fetch('/api/state');
    stateData = await r.json();
    const pill = document.getElementById('statusPill');
    if (stateData.streaming) {
      const vp = (stateData.voice_preset && stateData.voice_preset !== 'off') ? ' • ' + stateData.voice_preset.toUpperCase() : '';
      pill.textContent = stateData.muted ? 'MIC MUTED' : ('LIVE 48KHZ' + vp);
      pill.className = 'pill live';
    } else if ((stateData.connected_devices || []).length > 0) {
      pill.textContent = stateData.connected_devices[0].model + ' CONNECTED';
      pill.className = 'pill';
    } else {
      pill.textContent = 'READY';
      pill.className = 'pill';
    }
    const volPct = Math.round((stateData.sfx_volume || 0.85) * 100);
    document.getElementById('sfxVol').value = volPct;
    document.getElementById('sfxVolTxt').textContent = volPct + '%';
    document.getElementById('monChk').checked = !!stateData.monitor_sfx;
    const monActiveEl = document.getElementById('monActiveTxt');
    if (monActiveEl) {
      monActiveEl.textContent = stateData.monitor_output_label ? ('Đang xuất: ' + stateData.monitor_output_label) : '';
    }
    const monSel = document.getElementById('monDevSel');
    if (monSel) {
      const devs = stateData.monitor_devices || [];
      const curDev = stateData.monitor_device || '';
      const optsSig = JSON.stringify([devs, curDev]);
      if (optsSig !== lastMonOptsSig) {
        lastMonOptsSig = optsSig;
        monSel.innerHTML = '';
        const autoOpt = document.createElement('option');
        autoOpt.value = '';
        autoOpt.textContent = 'Tự động (theo thiết bị mặc định Windows)';
        monSel.appendChild(autoOpt);
        for (const d of devs) {
          const opt = document.createElement('option');
          opt.value = d;
          opt.textContent = d;
          monSel.appendChild(opt);
        }
        monSel.value = curDev;
      }
    }
    if (!voiceDragTimer) {
      const pitchVal = Number(stateData.voice_pitch || 0);
      const formantVal = Number(stateData.voice_formant || 1.0);
      const denoisePct = Math.round(Number(stateData.voice_denoise || 0) * 100);
      document.getElementById('pitchSlider').value = Math.max(3, Math.min(8, pitchVal || 5));
      document.getElementById('pitchTxt').textContent = (pitchVal > 0 ? '+' : '') + pitchVal.toFixed(1) + 'st';
      document.getElementById('formantSlider').value = Math.max(1.10, Math.min(1.20, formantVal || 1.15));
      document.getElementById('formantTxt').textContent = formantVal.toFixed(2) + 'x';
      document.getElementById('denoiseSlider').value = denoisePct;
      document.getElementById('denoiseTxt').textContent = denoisePct + '%';

      const rvcPitch = Number(stateData.rvc_pitch != null ? stateData.rvc_pitch : 11.0);
      document.getElementById('rvcPitchSlider').value = rvcPitch;
      document.getElementById('rvcPitchTxt').textContent = (rvcPitch > 0 ? '+' : '') + rvcPitch.toFixed(1) + 'st';
      document.getElementById('rvcDenoiseSlider').value = denoisePct;
      document.getElementById('rvcDenoiseTxt').textContent = denoisePct + '%';
      document.getElementById('rvcBlockSel').value = String(stateData.rvc_block_ms || 220);
      document.getElementById('rvcF0Sel').value = stateData.rvc_f0 || 'yin';
    }
    const engMode = stateData.voice_engine || 'dsp';
    const isRvc = engMode === 'rvc';
    document.getElementById('engRvcBtn').className = isRvc ? 'inv' : '';
    document.getElementById('engDspBtn').className = isRvc ? '' : 'inv';
    document.getElementById('rvcControlsBar').style.display = isRvc ? 'flex' : 'none';
    document.getElementById('dspControlsBar').style.display = isRvc ? 'none' : 'flex';
    const rvcStat = document.getElementById('rvcStatusTxt');
    if (rvcStat) {
      if (!stateData.rvc_available) {
        rvcStat.textContent = 'Chưa có model RVC ONNX';
      } else if (isRvc) {
        const prov = stateData.rvc_ready ? (stateData.rvc_provider || 'DirectML') : 'Đang nạp model...';
        const ms = stateData.rvc_infer_ms > 0 ? (` • ~${stateData.rvc_infer_ms} ms/block`) : '';
        rvcStat.textContent = `${prov}${ms}`;
      } else {
        rvcStat.textContent = 'Đang dùng DSP Praat (độ trễ thấp)';
      }
    }
    const rvcSel = document.getElementById('rvcVoiceSel');
    if (rvcSel) {
      const rv = stateData.rvc_voices || [];
      const curRv = stateData.rvc_voice || '';
      const rSig = JSON.stringify([rv, curRv]);
      if (rSig !== lastRvcOptsSig) {
        lastRvcOptsSig = rSig;
        rvcSel.innerHTML = '';
        for (const v of rv) {
          const opt = document.createElement('option');
          opt.value = v.id;
          opt.textContent = v.label;
          rvcSel.appendChild(opt);
        }
        rvcSel.value = curRv;
      }
    }
    document.getElementById('monVoiceChk').checked = !!stateData.monitor_voice;
    document.getElementById('monVoiceChkRvc').checked = !!stateData.monitor_voice;
    updateAbUi(stateData);
    renderVoicePresets();
    renderSections();
  } catch (e) {}
}

function renderVoicePresets() {
  if (!stateData) return;
  const host = document.getElementById('voiceGrid');
  const active = stateData.voice_preset || 'off';
  const presets = stateData.voice_presets || [];
  host.innerHTML = '';
  for (const vp of presets) {
    const btn = document.createElement('button');
    btn.className = 'pad' + (active === vp.id ? ' playing' : '');
    btn.style.minHeight = '64px';
    const sub = vp.id === 'off' ? 'Bypass' : `${vp.pitch > 0 ? '+' : ''}${Number(vp.pitch).toFixed(1)}st | ${Number(vp.formant).toFixed(2)}x`;
    btn.innerHTML = `<div><div class="ptitle">${vp.label}</div><div class="psub">${sub}</div></div>`;
    btn.onclick = () => selectVoicePreset(vp.id);
    host.appendChild(btn);
  }
}

async function selectVoicePreset(preset) {
  await fetch('/api/voice', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({preset}) });
  fetchState();
}

async function setVoiceEngine(voice_engine) {
  await fetch('/api/voice', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({voice_engine}) });
  fetchState();
}

function pushRvcParams() {
  const rvc_voice = document.getElementById('rvcVoiceSel').value;
  const rvc_pitch = parseFloat(document.getElementById('rvcPitchSlider').value);
  const rvc_block_ms = parseInt(document.getElementById('rvcBlockSel').value, 10);
  const rvc_f0 = document.getElementById('rvcF0Sel').value;
  document.getElementById('rvcPitchTxt').textContent = (rvc_pitch > 0 ? '+' : '') + rvc_pitch.toFixed(1) + 'st';
  clearTimeout(voiceDragTimer);
  voiceDragTimer = setTimeout(async () => {
    voiceDragTimer = null;
    await fetch('/api/voice', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ rvc_voice, rvc_pitch, rvc_block_ms, rvc_f0 })
    });
    fetchState();
  }, 120);
}

function pushRvcDenoise() {
  const denoise = parseInt(document.getElementById('rvcDenoiseSlider').value, 10) / 100.0;
  document.getElementById('rvcDenoiseTxt').textContent = Math.round(denoise * 100) + '%';
  clearTimeout(voiceDragTimer);
  voiceDragTimer = setTimeout(async () => {
    voiceDragTimer = null;
    await fetch('/api/voice', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ denoise })
    });
    fetchState();
  }, 120);
}

function pushVoiceCustom() {
  const pitch = parseFloat(document.getElementById('pitchSlider').value);
  const formant = parseFloat(document.getElementById('formantSlider').value);
  const denoise = parseInt(document.getElementById('denoiseSlider').value, 10) / 100.0;
  document.getElementById('pitchTxt').textContent = (pitch > 0 ? '+' : '') + pitch.toFixed(1) + 'st';
  document.getElementById('formantTxt').textContent = formant.toFixed(2) + 'x';
  document.getElementById('denoiseTxt').textContent = Math.round(denoise * 100) + '%';
  clearTimeout(voiceDragTimer);
  voiceDragTimer = setTimeout(async () => {
    voiceDragTimer = null;
    await fetch('/api/voice', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ pitch, formant, denoise })
    });
    fetchState();
  }, 120);
}

let abVersion = 0;
function updateAbUi(st) {
  const recBtn = document.getElementById('abRecBtn');
  const abStatus = document.getElementById('abStatus');
  const players = document.getElementById('abPlayers');
  if (st.ab_recording) {
    recBtn.textContent = '■ Dừng & So sánh';
    abStatus.textContent = 'Đang ghi âm giọng gốc từ mic điện thoại...';
  } else {
    recBtn.textContent = '● Ghi âm mẫu từ Mic ĐT';
    if (st.ab_ready) {
      abStatus.textContent = `Đã sẵn sàng (${(st.ab_duration_ms / 1000).toFixed(1)}s)`;
      players.style.display = 'grid';
      if (st.ab_version && st.ab_version !== abVersion) {
        abVersion = st.ab_version;
        document.getElementById('abBeforeAudio').src = '/api/ab/before.wav?v=' + abVersion;
        document.getElementById('abAfterAudio').src = '/api/ab/after.wav?v=' + abVersion;
      }
    } else {
      abStatus.textContent = 'Chưa có bản ghi mẫu';
      players.style.display = 'none';
    }
  }
}

async function abToggleRec() {
  if (stateData && stateData.ab_recording) {
    await fetch('/api/ab/record_stop', { method: 'POST' });
  } else {
    await fetch('/api/ab/record_start', { method: 'POST' });
  }
  fetchState();
}

async function abReprocess() {
  await fetch('/api/ab/reprocess', { method: 'POST' });
  fetchState();
}

async function abUploadWav(input) {
  const file = input.files[0];
  if (!file) return;
  const buf = await file.arrayBuffer();
  const r = await fetch('/api/ab/upload', { method: 'POST', body: buf });
  input.value = '';
  if (!r.ok) alert('Upload WAV thất bại: ' + await r.text());
  fetchState();
}

async function pushVoiceMonitor(val) {
  const monitor_voice = (typeof val === 'boolean') ? val : document.getElementById('monVoiceChk').checked;
  document.getElementById('monVoiceChk').checked = monitor_voice;
  document.getElementById('monVoiceChkRvc').checked = monitor_voice;
  await fetch('/api/voice', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ monitor_voice })
  });
}

function renderSections() {
  if (!stateData) return;
  const host = document.getElementById('sections');
  const playing = new Set(stateData.playing_ids || []);
  const all = stateData.pads || [];
  const groups = [
    ['valorant', 'VALORANT ULTS & FAKE SPIKE'],
    ['memes', 'MEME HÀI'],
    ['custom', 'CUSTOM']
  ];
  host.innerHTML = '';
  for (const [cat, title] of groups) {
    const pads = all.filter(p => p.category === cat);
    if (pads.length === 0) continue;
    const h = document.createElement('div');
    h.className = 'section-title';
    h.textContent = `${title} (${pads.length})`;
    host.appendChild(h);

    const grid = document.createElement('div');
    grid.className = 'grid';
    for (const p of pads) {
      const btn = document.createElement('button');
      btn.className = 'pad' + (playing.has(p.id) ? ' playing' : '');
      btn.innerHTML = `<div><div class="ptitle">${p.title}</div><div class="psub">${p.subtitle}</div></div>
        <div class="pdur">${(p.duration_ms/1000).toFixed(1)}s</div>`;
      btn.onclick = () => playPad(p.id);
      grid.appendChild(btn);
    }
    host.appendChild(grid);
  }
}

async function playPad(id) {
  await fetch('/api/play', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({id}) });
  fetchState();
}

async function stopAll() {
  await fetch('/api/stop_all', { method: 'POST' });
  fetchState();
}

async function reloadSounds() {
  await fetch('/api/reload', { method: 'POST' });
  fetchState();
}

async function pushSettings() {
  const vol = parseInt(document.getElementById('sfxVol').value, 10) / 100.0;
  document.getElementById('sfxVolTxt').textContent = Math.round(vol * 100) + '%';
  const mon = document.getElementById('monChk').checked;
  await fetch('/api/settings', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ sfx_volume: vol, monitor_sfx: mon })
  });
}

async function pushMonitorDevice() {
  const sel = document.getElementById('monDevSel');
  if (!sel) return;
  await fetch('/api/settings', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ monitor_device: sel.value })
  });
  fetchState();
}

async function refreshAudioDevices() {
  await fetch('/api/refresh_audio', { method: 'POST' });
  fetchState();
}

async function uploadFile(input) {
  const file = input.files[0];
  if (!file) return;
  const buf = await file.arrayBuffer();
  const r = await fetch('/api/upload?name=' + encodeURIComponent(file.name), { method: 'POST', body: buf });
  input.value = '';
  if (r.ok) {
    fetchState();
  } else {
    alert('Upload thất bại: ' + await r.text());
  }
}

fetchState();
setInterval(fetchState, 900);
</script>
</body>
</html>
"""


def make_control_handler(controller):
    class ControlHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0 or length > 25_000_000:
                return b""
            return self.rfile.read(length)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                body = WEB_DECK_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/state":
                self._send_json(200, controller.get_api_state())
                return

            if parsed.path in ("/api/ab/before.wav", "/api/ab/after.wav"):
                fpath = AB_BEFORE_PATH if parsed.path.endswith("before.wav") else AB_AFTER_PATH
                if not os.path.exists(fpath):
                    self._send_json(404, {"error": "ab_file_not_ready"})
                    return
                with open(fpath, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/play":
                raw = self._read_body()
                try:
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                pad_id = str(data.get("id", ""))
                ok = controller.audio.play_sfx(pad_id)
                if ok:
                    self._send_json(200, {"ok": True, "id": pad_id})
                else:
                    self._send_json(404, {"ok": False, "error": "pad_not_found"})
                return

            if parsed.path == "/api/stop_all":
                controller.audio.stop_all_sfx()
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/reload":
                cnt = controller.soundboard.reload()
                self._send_json(200, {"ok": True, "count": cnt})
                return

            if parsed.path == "/api/settings":
                raw = self._read_body()
                try:
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                controller.apply_settings(data)
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/refresh_audio":
                controller.audio.refresh_devices(reinit_portaudio=True)
                self._send_json(200, {
                    "ok": True,
                    "monitor_output_label": controller.audio.monitor_output_label,
                    "monitor_devices": controller.audio.get_monitor_devices_list(),
                })
                return

            if parsed.path == "/api/voice":
                raw = self._read_body()
                try:
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                st = controller.apply_voice(data)
                self._send_json(200, {"ok": True, "voice": st})
                return

            if parsed.path == "/api/ab/record_start":
                controller.ab_start_record()
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/ab/record_stop":
                ok, dur_ms = controller.ab_stop_and_process()
                self._send_json(200, {"ok": ok, "duration_ms": dur_ms})
                return

            if parsed.path == "/api/ab/reprocess":
                ok, dur_ms = controller.ab_reprocess()
                self._send_json(200, {"ok": ok, "duration_ms": dur_ms})
                return

            if parsed.path == "/api/ab/upload":
                raw = self._read_body()
                if not raw:
                    self._send_json(400, {"error": "empty_body"})
                    return
                try:
                    dur_ms = controller.ab_load_uploaded_wav(raw)
                    self._send_json(200, {"ok": True, "duration_ms": dur_ms})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/upload":
                qs = urllib.parse.parse_qs(parsed.query)
                fname = qs.get("name", ["custom.wav"])[0]
                raw = self._read_body()
                if not raw:
                    self._send_json(400, {"error": "empty_body"})
                    return
                try:
                    stem = controller.soundboard.save_uploaded_sound(fname, raw)
                    self._send_json(200, {"ok": True, "name": stem})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            self._send_json(404, {"error": "not_found"})

    return ControlHandler


class PhoneMicController:
    def __init__(self, cfg, force_no_speaker=False):
        self.cfg = cfg
        self.port = int(cfg.get("port", DEFAULT_PORT))
        self.control_port = int(cfg.get("control_port", DEFAULT_CONTROL_PORT))
        self.adb_path = find_adb_path()
        self.soundboard = SoundboardManager()
        monitor = False if force_no_speaker else bool(cfg.get("monitor_speakers", False))
        monitor_sfx = False if force_no_speaker else bool(cfg.get("monitor_sfx", True))
        monitor_voice = False if force_no_speaker else bool(cfg.get("monitor_voice", False))
        self.audio = AudioOutputEngine(
            self.soundboard,
            monitor_speakers=monitor,
            muted=bool(cfg.get("muted", False)),
            sfx_volume=float(cfg.get("sfx_volume", 0.85)),
            monitor_sfx=monitor_sfx,
            monitor_sfx_volume=float(cfg.get("monitor_sfx_volume", 0.60)),
            monitor_device_name=str(cfg.get("monitor_device", "")),
            voice_preset=str(cfg.get("voice_preset", "vn_girl")),
            voice_engine=str(cfg.get("voice_engine", "rvc")),
            rvc_voice=str(cfg.get("rvc_voice", "tsukuyomi")),
            rvc_pitch=float(cfg.get("rvc_pitch", 11.0)),
            rvc_block_ms=int(cfg.get("rvc_block_ms", 220)),
            rvc_f0=str(cfg.get("rvc_f0", "yin")),
            voice_pitch=cfg.get("voice_pitch", 5.0),
            voice_formant=cfg.get("voice_formant", 1.15),
            voice_denoise=cfg.get("voice_denoise", 0.35),
            monitor_voice=monitor_voice,
        )
        if not force_no_speaker:
            self.audio.voice_changer.preload_rvc_if_active()
        self.ab_lock = threading.Lock()
        self.ab_recording = False
        self.ab_buffer = []
        self.ab_samples = 0
        self.ab_ready = os.path.exists(AB_BEFORE_PATH) and os.path.exists(AB_AFTER_PATH)
        self.ab_duration_ms = 0
        self.ab_version = int(time.time()) if self.ab_ready else 0
        self.stop_event = threading.Event()
        self.state_lock = threading.Lock()

        self.streaming = False
        self.connected_devices = []
        self.known_serials = set()
        self.frames_received = 0
        self.last_sample_rate = 0
        self.last_channels = 0
        self.last_bits = 0
        self.peak_rms = 0.0
        self.on_change_callback = None

        self._server_sock = None
        self._client_sock = None
        self._http_server = None
        self._tcp_thread = None
        self._adb_thread = None
        self._http_thread = None

    def set_on_change(self, cb):
        self.on_change_callback = cb

    def _notify_ui(self):
        cb = self.on_change_callback
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def get_api_state(self):
        with self.state_lock:
            streaming = self.streaming
            devs = [{"serial": s, "model": m} for s, m in self.connected_devices]
        vst = self.audio.voice_changer.get_state()
        return {
            "streaming": streaming,
            "muted": self.audio.muted,
            "connected_devices": devs,
            "output_label": self.audio.output_label,
            "sfx_volume": self.audio.sfx_volume,
            "monitor_sfx": self.audio.monitor_sfx,
            "monitor_sfx_volume": self.audio.monitor_sfx_volume,
            "monitor_device": self.audio.monitor_device_name,
            "monitor_output_label": self.audio.monitor_output_label,
            "monitor_devices": self.audio.get_monitor_devices_list(),
            "playing_ids": self.audio.get_playing_ids(),
            "voice_preset": vst["preset"],
            "voice_pitch": vst["pitch"],
            "voice_formant": vst["formant"],
            "voice_denoise": vst["denoise"],
            "voice_engine": vst["engine_mode"],
            "rvc_available": vst["rvc_available"],
            "rvc_ready": vst["rvc_ready"],
            "rvc_provider": vst["rvc_provider"],
            "rvc_voice": vst["rvc_voice"],
            "rvc_voices": vst["rvc_voices"],
            "rvc_pitch": vst["rvc_pitch"],
            "rvc_block_ms": vst["rvc_block_ms"],
            "rvc_f0": vst["rvc_f0"],
            "rvc_infer_ms": vst["rvc_infer_ms"],
            "monitor_voice": self.audio.monitor_voice,
            "voice_presets": get_presets_list(),
            "ab_recording": self.ab_recording,
            "ab_ready": self.ab_ready,
            "ab_duration_ms": self.ab_duration_ms,
            "ab_version": self.ab_version,
            "pads": self.soundboard.get_metadata_list(),
        }

    def ab_start_record(self):
        with self.ab_lock:
            self.ab_buffer = []
            self.ab_samples = 0
            self.ab_recording = True
        LOG.info("A/B Test: Bat dau ghi am mau tu mic dien thoai.")

    def _ab_process_raw(self, raw_mono_48k: np.ndarray) -> int:
        save_wav_mono_48k(AB_BEFORE_PATH, raw_mono_48k, TARGET_SR)
        processed = self.audio.voice_changer.process_offline(raw_mono_48k)
        save_wav_mono_48k(AB_AFTER_PATH, processed, TARGET_SR)
        dur_ms = int(round(len(raw_mono_48k) * 1000.0 / TARGET_SR))
        with self.ab_lock:
            self.ab_ready = True
            self.ab_duration_ms = dur_ms
            self.ab_version += 1
        LOG.info("A/B Test: Da tao file so sanh truoc/sau (%d ms).", dur_ms)
        return dur_ms

    def ab_stop_and_process(self):
        with self.ab_lock:
            self.ab_recording = False
            chunks = self.ab_buffer
            self.ab_buffer = []
            self.ab_samples = 0
        if not chunks:
            return False, 0
        raw = np.concatenate(chunks).astype(np.float32)
        dur_ms = self._ab_process_raw(raw)
        return True, dur_ms

    def ab_reprocess(self):
        if not os.path.exists(AB_BEFORE_PATH):
            return False, 0
        raw, _ = load_wav_mono_48k(AB_BEFORE_PATH)
        dur_ms = self._ab_process_raw(raw)
        return True, dur_ms

    def ab_load_uploaded_wav(self, raw_bytes: bytes) -> int:
        with open(AB_BEFORE_PATH, "wb") as f:
            f.write(raw_bytes)
        raw, _ = load_wav_mono_48k(AB_BEFORE_PATH)
        if len(raw) > TARGET_SR * 20:
            raw = raw[: TARGET_SR * 20]
        return self._ab_process_raw(raw)

    def apply_voice(self, data: dict):
        if "voice_engine" in data and data["voice_engine"] is not None:
            st = self.audio.voice_changer.set_engine_mode(str(data["voice_engine"]))
            self.cfg["voice_engine"] = st["engine_mode"]
            if st["engine_mode"] == "rvc":
                self.audio.voice_changer.preload_rvc_if_active()
        if "preset" in data and data["preset"] is not None:
            st = self.audio.voice_changer.set_preset(str(data["preset"]))
            self.cfg["voice_preset"] = st["preset"]
            self.cfg["voice_pitch"] = st["pitch"]
            self.cfg["voice_formant"] = st["formant"]
            self.cfg["voice_denoise"] = st["denoise"]
            self.cfg["rvc_voice"] = st["rvc_voice"]
            self.cfg["rvc_pitch"] = st["rvc_pitch"]
        if "rvc_voice" in data or "rvc_pitch" in data or "rvc_block_ms" in data or "rvc_f0" in data:
            st = self.audio.voice_changer.set_rvc_params(
                voice_id=data.get("rvc_voice"),
                pitch=data.get("rvc_pitch"),
                block_ms=data.get("rvc_block_ms"),
                f0_method=data.get("rvc_f0"),
            )
            self.cfg["voice_preset"] = st["preset"]
            self.cfg["rvc_voice"] = st["rvc_voice"]
            self.cfg["rvc_pitch"] = st["rvc_pitch"]
            self.cfg["rvc_block_ms"] = st["rvc_block_ms"]
            self.cfg["rvc_f0"] = st["rvc_f0"]
        if "pitch" in data or "formant" in data or "denoise" in data:
            st = self.audio.voice_changer.set_params(
                pitch=data.get("pitch"),
                formant=data.get("formant"),
                denoise=data.get("denoise"),
            )
            self.cfg["voice_preset"] = st["preset"]
            self.cfg["voice_pitch"] = st["pitch"]
            self.cfg["voice_formant"] = st["formant"]
            self.cfg["voice_denoise"] = st["denoise"]
        if "monitor_voice" in data:
            mv = bool(data["monitor_voice"])
            self.cfg["monitor_voice"] = mv
            self.audio.set_monitor_voice(mv)
        save_config(self.cfg)
        self._notify_ui()
        res = self.audio.voice_changer.get_state()
        res["monitor_voice"] = self.audio.monitor_voice
        LOG.info("Voice Changer: %s", res)
        return res

    def apply_settings(self, data: dict):
        if "sfx_volume" in data:
            v = max(0.0, min(1.5, float(data["sfx_volume"])))
            self.cfg["sfx_volume"] = v
            self.audio.set_sfx_volume(v)
        if "monitor_sfx" in data:
            m = bool(data["monitor_sfx"])
            self.cfg["monitor_sfx"] = m
            self.audio.set_monitor_sfx(m)
        if "monitor_sfx_volume" in data:
            mv = max(0.0, min(1.5, float(data["monitor_sfx_volume"])))
            self.cfg["monitor_sfx_volume"] = mv
            self.audio.set_monitor_sfx_volume(mv)
        if "monitor_device" in data:
            md = str(data.get("monitor_device") or "").strip()
            if md.lower() == "auto":
                md = ""
            self.cfg["monitor_device"] = md
            self.audio.set_monitor_device(md)
        save_config(self.cfg)
        self._notify_ui()

    def start(self):
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.bind(("127.0.0.1", self.port))
        self._server_sock.listen(2)
        self._server_sock.settimeout(1.0)
        LOG.info("TCP server dang lang nghe tren 127.0.0.1:%d (ADB: %s)", self.port, self.adb_path)

        self._http_server = ThreadingHTTPServer(("127.0.0.1", self.control_port), make_control_handler(self))
        LOG.info("HTTP Stream Deck dang lang nghe tren http://127.0.0.1:%d/", self.control_port)

        self._tcp_thread = threading.Thread(target=self._tcp_loop, daemon=True)
        self._tcp_thread.start()

        self._http_thread = threading.Thread(target=self._http_server.serve_forever, daemon=True)
        self._http_thread.start()

        self._adb_thread = threading.Thread(target=self._adb_loop, daemon=True)
        self._adb_thread.start()

    def stop(self):
        self.stop_event.set()
        if self._http_server is not None:
            try:
                self._http_server.shutdown()
                self._http_server.server_close()
            except Exception:
                pass
        if self._client_sock is not None:
            try:
                self._client_sock.close()
            except Exception:
                pass
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except Exception:
                pass
        self.audio.stop_all_streams()

    def _recv_exact(self, conn, n):
        chunks = []
        got = 0
        while got < n and not self.stop_event.is_set():
            data = conn.recv(n - got)
            if not data:
                return None
            chunks.append(data)
            got += len(data)
        if got < n:
            return None
        return b"".join(chunks)

    def _tcp_loop(self):
        while not self.stop_event.is_set():
            try:
                conn, addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            LOG.info("Dien thoai da ket noi TCP tu %s", addr)
            self._client_sock = conn
            try:
                conn.settimeout(5.0)
                header = self._recv_exact(conn, 12)
                if not header or header[:4] != b"PMIC":
                    LOG.warning("Header khong hop le tu %s", addr)
                    continue

                sample_rate, channels, bits = struct.unpack("<IHH", header[4:12])
                if bits != 16 or channels not in (1, 2) or not (8000 <= sample_rate <= 96000):
                    LOG.warning("Dinh dang audio khong ho tro: sr=%d ch=%d bits=%d", sample_rate, channels, bits)
                    continue

                LOG.info("Bat dau nhan audio: %d Hz, %d ch, %d-bit", sample_rate, channels, bits)
                with self.state_lock:
                    self.streaming = True
                    self.last_sample_rate = sample_rate
                    self.last_channels = channels
                    self.last_bits = bits
                self.audio.start_phone_stream(sample_rate)
                self._notify_ui()

                frame_bytes = 480 * channels * 2
                while not self.stop_event.is_set():
                    try:
                        pcm = self._recv_exact(conn, frame_bytes)
                    except socket.timeout:
                        continue
                    if not pcm:
                        break

                    arr = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
                    if channels == 2:
                        arr = arr.reshape(-1, 2).mean(axis=1)

                    rms = float(np.sqrt(np.mean(arr * arr))) if len(arr) > 0 else 0.0
                    with self.ab_lock:
                        if self.ab_recording and self.ab_samples < TARGET_SR * 15:
                            rec_chunk = resample_mono(arr, sample_rate, TARGET_SR) if sample_rate != TARGET_SR else arr.copy()
                            self.ab_buffer.append(rec_chunk)
                            self.ab_samples += len(rec_chunk)
                    self.audio.push_pcm_float(arr, sample_rate)

                    with self.state_lock:
                        self.frames_received += 1
                        if rms > self.peak_rms:
                            self.peak_rms = rms
            except Exception as exc:
                if not self.stop_event.is_set():
                    LOG.info("Ngat ket noi luong audio: %s", exc)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
                self._client_sock = None
                self.audio.stop_phone_stream()
                with self.state_lock:
                    self.streaming = False
                self._notify_ui()
                LOG.info("Da dung nhan audio tu dien thoai.")

    def _setup_adb_reverse(self, serial: str):
        rc1, _, err1 = run_adb(self.adb_path, ["-s", serial, "reverse", f"tcp:{self.port}", f"tcp:{self.port}"])
        rc2, _, err2 = run_adb(self.adb_path, ["-s", serial, "reverse", f"tcp:{self.control_port}", f"tcp:{self.control_port}"])
        if rc1 == 0 and rc2 == 0:
            LOG.info("Da thiet lap adb reverse tcp:%d & tcp:%d cho %s", self.port, self.control_port, serial)
        else:
            LOG.warning("adb reverse loi cho %s: %s / %s", serial, err1, err2)

    def trigger_phone_mic(self, serial=None, start=True):
        if not self.adb_path:
            self.adb_path = find_adb_path()
        if not self.adb_path:
            return False
        target = serial
        if not target:
            devs = list_connected_devices(self.adb_path)
            if not devs:
                return False
            target = devs[0][0]

        self._setup_adb_reverse(target)
        if start:
            rc, out, err = run_adb(
                self.adb_path,
                ["-s", target, "shell", "am", "start", "-n", ANDROID_ACTIVITY, "--ez", "auto_start", "true"],
            )
        else:
            rc, out, err = run_adb(
                self.adb_path,
                ["-s", target, "shell", "am", "start", "-n", ANDROID_ACTIVITY, "--ez", "stop_mic", "true"],
            )
        LOG.info("Trigger phone mic (serial=%s start=%s) rc=%d out=%s err=%s", target, start, rc, out, err)
        return rc == 0

    def _is_pkg_installed(self, serial):
        rc, out, _ = run_adb(self.adb_path, ["-s", serial, "shell", "pm", "list", "packages", ANDROID_PKG])
        return rc == 0 and ANDROID_PKG in out

    def _adb_loop(self):
        while not self.stop_event.is_set():
            if not self.adb_path:
                self.adb_path = find_adb_path()
            if self.adb_path:
                devs = list_connected_devices(self.adb_path)
                current_serials = {s for s, _ in devs}
                newly_connected = current_serials - self.known_serials

                changed = devs != self.connected_devices
                self.connected_devices = devs
                self.known_serials = current_serials

                for serial in newly_connected:
                    LOG.info("Phat hien thiet bi ADB moi: %s", serial)
                    self._setup_adb_reverse(serial)

                    if self.cfg.get("auto_start_phone", True):
                        if self._is_pkg_installed(serial):
                            self.trigger_phone_mic(serial=serial, start=True)
                        else:
                            LOG.warning("Chua cai %s tren thiet bi %s", ANDROID_PKG, serial)

                if changed:
                    self._notify_ui()

            if self.audio.check_default_output_changed():
                self._notify_ui()

            self.stop_event.wait(1.5)


def draw_tray_icon(color_hex: str) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill="#0F172A", outline=color_hex, width=5)
    d.rounded_rectangle((24, 14, 40, 36), radius=8, fill="#FFFFFF")
    d.arc((18, 22, 46, 44), start=0, end=180, fill=color_hex, width=4)
    d.line((32, 44, 32, 52), fill=color_hex, width=4)
    d.line((23, 52, 41, 52), fill=color_hex, width=4)
    return img


def run_tray_app():
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "Local\\PhoneMicPC_SingleInstance_Mutex")
    if kernel32.GetLastError() == 183:
        LOG.info("PhoneMic PC da dang chay o System Tray.")
        return

    cfg = load_config()
    controller = PhoneMicController(cfg)
    try:
        controller.start()
    except OSError as exc:
        LOG.error("Khong the mo cong TCP %d/%d: %s", controller.port, controller.control_port, exc)
        return

    icon_holder = {"icon": None}

    def current_status_text(_item=None):
        if controller.streaming:
            if controller.audio.muted:
                return "Trạng thái: Đang tắt tiếng (Muted)"
            dev_label = controller.connected_devices[0][1] if controller.connected_devices else "Android"
            return f"Trạng thái: Đang thu live ({dev_label})"
        if controller.connected_devices:
            dev_label = controller.connected_devices[0][1]
            return f"Trạng thái: Đã kết nối {dev_label} (Chờ bật mic)"
        return "Trạng thái: Đang chờ cắm cáp USB ADB..."

    def current_output_text(_item=None):
        return f"Đầu ra: {controller.audio.output_label}"

    def current_monitor_text(_item=None):
        return f"Nghe thử (Monitor): {controller.audio.monitor_output_label}"

    def refresh_icon():
        ic = icon_holder.get("icon")
        if ic is None:
            return
        if controller.streaming:
            color = "#F59E0B" if controller.audio.muted else "#22C55E"
        elif controller.connected_devices:
            color = "#38BDF8"
        else:
            color = "#64748B"
        ic.icon = draw_tray_icon(color)
        ic.title = f"PhoneMic Deck PC\n{current_status_text()}\n{current_output_text()}\n{current_monitor_text()}"
        ic.update_menu()

    controller.set_on_change(refresh_icon)

    def on_open_web_deck(icon, item):
        webbrowser.open(f"http://127.0.0.1:{controller.control_port}/")

    def on_stop_all_sfx(icon, item):
        controller.audio.stop_all_sfx()

    def on_start_phone(icon, item):
        threading.Thread(target=lambda: controller.trigger_phone_mic(start=True), daemon=True).start()

    def on_stop_phone(icon, item):
        threading.Thread(target=lambda: controller.trigger_phone_mic(start=False), daemon=True).start()

    def on_toggle_mute(icon, item):
        new_val = not bool(cfg.get("muted", False))
        cfg["muted"] = new_val
        controller.audio.set_muted(new_val)
        save_config(cfg)
        refresh_icon()

    def on_toggle_monitor_sfx(icon, item):
        new_val = not bool(cfg.get("monitor_sfx", True))
        cfg["monitor_sfx"] = new_val
        controller.audio.set_monitor_sfx(new_val)
        save_config(cfg)
        refresh_icon()

    def on_toggle_monitor_voice(icon, item):
        new_val = not bool(cfg.get("monitor_voice", False))
        controller.apply_voice({"monitor_voice": new_val})

    def make_engine_handler(mode):
        def _handler(icon, item):
            controller.apply_voice({"voice_engine": mode})
        return _handler

    def make_voice_handler(preset_id):
        def _handler(icon, item):
            controller.apply_voice({"preset": preset_id})
        return _handler

    voice_menu_items = [
        pystray.MenuItem(
            "Engine: AI RVC Local (Radeon 780M)",
            make_engine_handler("rvc"),
            checked=lambda item: controller.audio.voice_changer.get_state()["engine_mode"] == "rvc",
            radio=True,
        ),
        pystray.MenuItem(
            "Engine: DSP Nhanh (Praat)",
            make_engine_handler("dsp"),
            checked=lambda item: controller.audio.voice_changer.get_state()["engine_mode"] == "dsp",
            radio=True,
        ),
        pystray.Menu.SEPARATOR,
    ] + [
        pystray.MenuItem(
            VOICE_PRESETS[pid]["label"],
            make_voice_handler(pid),
            checked=lambda item, p=pid: controller.audio.voice_changer.get_state()["preset"] == p,
            radio=True,
        )
        for pid in PRESET_ORDER
    ]
    voice_menu_items.append(pystray.Menu.SEPARATOR)
    voice_menu_items.append(
        pystray.MenuItem(
            "Nghe thử giọng đã đổi (Voice Monitor)",
            on_toggle_monitor_voice,
            checked=lambda item: bool(controller.audio.monitor_voice),
        )
    )
    voice_submenu = pystray.Menu(*voice_menu_items)

    def on_toggle_monitor(icon, item):
        new_val = not bool(cfg.get("monitor_speakers", False))
        cfg["monitor_speakers"] = new_val
        controller.audio.set_monitor_speakers(new_val)
        save_config(cfg)
        refresh_icon()

    def on_toggle_autostart_phone(icon, item):
        new_val = not bool(cfg.get("auto_start_phone", True))
        cfg["auto_start_phone"] = new_val
        save_config(cfg)
        refresh_icon()

    def on_toggle_windows_autostart(icon, item):
        set_autostart(not is_autostart_enabled())
        refresh_icon()

    def on_open_custom_dir(icon, item):
        os.makedirs(CUSTOM_SOUNDS_DIR, exist_ok=True)
        os.startfile(CUSTOM_SOUNDS_DIR)

    def on_reload_sounds(icon, item):
        controller.soundboard.reload()

    def on_refresh_audio(icon, item):
        controller.audio.refresh_devices(reinit_portaudio=True)
        refresh_icon()

    def on_install_vbcable(icon, item):
        if os.path.exists(INSTALL_VBCABLE_BAT):
            subprocess.Popen(["cmd.exe", "/c", INSTALL_VBCABLE_BAT], creationflags=CREATE_NO_WINDOW)

    def on_open_log(icon, item):
        if os.path.exists(LOG_PATH):
            os.startfile(LOG_PATH)

    def on_exit(icon, item):
        controller.stop()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(current_status_text, None, enabled=False),
        pystray.MenuItem(current_output_text, None, enabled=False),
        pystray.MenuItem(current_monitor_text, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Mở Stream Deck (Web UI)", on_open_web_deck, default=True),
        pystray.MenuItem("Đổi giọng (Voice Changer)", voice_submenu),
        pystray.MenuItem("Dừng tất cả âm thanh SFX", on_stop_all_sfx),
        pystray.MenuItem("Bật mic trên điện thoại", on_start_phone),
        pystray.MenuItem("Tắt mic trên điện thoại", on_stop_phone),
        pystray.MenuItem(
            "Tắt tiếng (Mute)",
            on_toggle_mute,
            checked=lambda item: bool(cfg.get("muted", False)),
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            "Nghe Meme/Ult trên tai nghe (SFX Monitor)",
            on_toggle_monitor_sfx,
            checked=lambda item: bool(cfg.get("monitor_sfx", True)),
        ),
        pystray.MenuItem(
            "Phát thử mic ra loa laptop (Monitor)",
            on_toggle_monitor,
            checked=lambda item: bool(cfg.get("monitor_speakers", False)),
        ),
        pystray.MenuItem(
            "Tự bật mic khi cắm cáp USB",
            on_toggle_autostart_phone,
            checked=lambda item: bool(cfg.get("auto_start_phone", True)),
        ),
        pystray.MenuItem(
            "Tự khởi động cùng Windows",
            on_toggle_windows_autostart,
            checked=lambda item: is_autostart_enabled(),
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Mở thư mục âm thanh tùy chỉnh", on_open_custom_dir),
        pystray.MenuItem("Tải lại danh sách âm thanh", on_reload_sounds),
        pystray.MenuItem("Làm mới thiết bị âm thanh", on_refresh_audio),
        pystray.MenuItem("Cài đặt VB-Cable (Micro ảo)...", on_install_vbcable),
        pystray.MenuItem("Mở file log", on_open_log),
        pystray.MenuItem("Thoát", on_exit),
    )

    icon = pystray.Icon("PhoneMicPC", draw_tray_icon("#64748B"), "PhoneMic Deck PC", menu)
    icon_holder["icon"] = icon
    refresh_icon()
    icon.run()
    if mutex:
        kernel32.CloseHandle(mutex)


def run_self_test():
    cfg = load_config()
    controller = PhoneMicController(cfg, force_no_speaker=True)
    controller.start()
    try:
        # 1. Verify Soundboard + HTTP API
        with urllib.request.urlopen(f"http://127.0.0.1:{controller.control_port}/api/state", timeout=5) as r:
            state = json.loads(r.read().decode("utf-8"))
        pad_count = len(state.get("pads", []))
        print(f"[INFO] Soundboard HTTP /api/state: {pad_count} pads loaded.")
        if pad_count < 25:
            print(f"[FAIL] Ky vong >= 25 pads nhung chi co {pad_count}")
            return 5

        req = urllib.request.Request(
            f"http://127.0.0.1:{controller.control_port}/api/play",
            data=json.dumps({"id": "val_raze"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            play_res = json.loads(r.read().decode("utf-8"))
        if not play_res.get("ok"):
            print(f"[FAIL] /api/play that bai: {play_res}")
            return 6
        time.sleep(0.15)
        playing = controller.audio.get_playing_ids()
        print(f"[INFO] Active SFX playing: {playing}")
        req_stop = urllib.request.Request(
            f"http://127.0.0.1:{controller.control_port}/api/stop_all",
            data=b"{}",
            method="POST",
        )
        urllib.request.urlopen(req_stop, timeout=5).read()

        # 1b. Verify Voice Changer API switching
        for vp in ("vn_girl", "banhbeo", "off"):
            req_v = urllib.request.Request(
                f"http://127.0.0.1:{controller.control_port}/api/voice",
                data=json.dumps({"preset": vp}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_v, timeout=5) as rv:
                vres = json.loads(rv.read().decode("utf-8"))
            if not vres.get("ok") or vres["voice"]["preset"] != vp:
                print(f"[FAIL] /api/voice preset={vp} that bai: {vres}")
                return 7
        print("[INFO] Voice Changer HTTP /api/voice: vn_girl -> banhbeo -> off OK.")

        # 2. Verify ADB + live PCM from connected phone
        adb_path = controller.adb_path
        devs = list_connected_devices(adb_path)
        if not devs:
            print("[FAIL] Khong thay thiet bi ADB nao ket noi.")
            return 2

        serial, model = devs[0]
        print(f"[INFO] Thiet bi ADB: {model} ({serial})")
        ok = controller.trigger_phone_mic(serial=serial, start=True)
        if not ok:
            print("[FAIL] Khong the kich hoat MainActivity tren dien thoai.")
            return 3

        deadline = time.time() + 15.0
        while time.time() < deadline:
            with controller.state_lock:
                frames = controller.frames_received
                sr = controller.last_sample_rate
                ch = controller.last_channels
                bits = controller.last_bits
                peak = controller.peak_rms
            if frames >= 30:
                print(
                    f"[PASS] Nhan thanh cong {frames} khung PCM "
                    f"({sr} Hz, {ch} ch, {bits}-bit, peak_rms={peak:.4f}) "
                    f"| Pads={pad_count} | Output={controller.audio.output_mode} ({controller.audio.output_label})"
                )
                controller.trigger_phone_mic(serial=serial, start=False)
                time.sleep(0.5)
                return 0
            time.sleep(0.2)

        print(f"[FAIL] Het thoi gian cho nhung chi nhan duoc {controller.frames_received} khung PCM.")
        controller.trigger_phone_mic(serial=serial, start=False)
        return 4
    finally:
        controller.stop()


def main():
    parser = argparse.ArgumentParser(description="PhoneMic Deck PC Auto-On Companion")
    parser.add_argument("--install-autostart", action="store_true")
    parser.add_argument("--uninstall-autostart", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.install_autostart:
        set_autostart(True)
        print("OK: Da cai dat tu khoi dong cung Windows.")
        return 0
    if args.uninstall_autostart:
        set_autostart(False)
        print("OK: Da go tu khoi dong cung Windows.")
        return 0
    if args.self_test:
        return run_self_test()

    run_tray_app()
    return 0


if __name__ == "__main__":
    sys.exit(main())
