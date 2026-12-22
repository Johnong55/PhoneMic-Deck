import argparse
import collections
import ctypes
import json
import logging
import logging.handlers
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import winreg

import numpy as np
import pystray
import sounddevice as sd
from PIL import Image, ImageDraw

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LOG_PATH = os.path.join(APP_DIR, "phonemic_pc.log")

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "PhoneMicPC"
ANDROID_PKG = "com.phonemic.live"
ANDROID_ACTIVITY = "com.phonemic.live/.MainActivity"
DEFAULT_PORT = 27190
TARGET_SR = 48000
CREATE_NO_WINDOW = 0x08000000

DEFAULT_CONFIG = {
    "auto_start_phone": True,
    "monitor_speakers": False,
    "muted": False,
    "port": DEFAULT_PORT,
}


def setup_logging():
    logger = logging.getLogger("PhoneMicPC")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        fh = logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=500_000, backupCount=1, encoding="utf-8"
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
                for k in DEFAULT_CONFIG:
                    if k in data:
                        cfg[k] = data[k]
        except Exception as exc:
            LOG.warning("Khong doc duoc config.json (%s), dung mac dinh.", exc)
    return cfg


def save_config(cfg):
    try:
        clean = {k: cfg.get(k, DEFAULT_CONFIG[k]) for k in DEFAULT_CONFIG}
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(clean, f, indent=2, ensure_ascii=False)
    except Exception as exc:
        LOG.error("Loi luu config.json: %s", exc)


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(val)
    except OSError:
        return False


def set_autostart(enabled: bool):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            py_dir = os.path.dirname(sys.executable)
            pythonw = os.path.join(py_dir, "pythonw.exe")
            exe = pythonw if os.path.exists(pythonw) else sys.executable
            script = os.path.abspath(__file__)
            winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, f'"{exe}" "{script}"')
        else:
            try:
                winreg.DeleteValue(key, RUN_REG_NAME)
            except FileNotFoundError:
                pass


def find_adb_path() -> str:
    which = shutil.which("adb")
    if which:
        return which
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        os.path.expandvars(r"%ANDROID_HOME%\platform-tools\adb.exe"),
        os.path.expandvars(r"%ANDROID_SDK_ROOT%\platform-tools\adb.exe"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return ""


def run_adb(adb_path: str, args: list, timeout: int = 8):
    try:
        res = subprocess.run(
            [adb_path] + args,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except Exception as exc:
        return -1, "", str(exc)


def list_connected_devices(adb_path: str):
    if not adb_path:
        return []
    rc, out, _ = run_adb(adb_path, ["devices", "-l"], timeout=5)
    if rc != 0:
        return []
    devs = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serial = parts[0]
            model = serial
            for tok in parts[2:]:
                if tok.startswith("model:"):
                    model = tok.split(":", 1)[1].replace("_", " ")
                    break
            devs.append((serial, model))
    return devs


def resample_mono(samples: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(samples) < 2:
        return samples
    new_len = max(1, int(round(len(samples) * float(dst_sr) / float(src_sr))))
    x_old = np.linspace(0.0, 1.0, len(samples), endpoint=False)
    x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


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


class AudioOutputEngine:
    """Ultra-low-latency direct 48 kHz phone mic -> VB-Cable bridge (zero FX, zero GPU, zero crackling)."""

    PRIME_FRAMES = 4       # 40 ms jitter cushion (absorbs USB/ADB jitter cleanly)
    HIGH_WATER_FRAMES = 14 # 140 ms soft crossfade trim threshold (prevents clicky hard drops)

    def __init__(self, monitor_speakers=False, muted=False):
        self._lock = threading.Lock()
        self._buf_lock = threading.Lock()
        self._queue = collections.deque(maxlen=24)
        self._residual = np.empty(0, dtype=np.float32)
        self._primed = False
        self._need_fadein = False
        self.underflow_count = 0
        self._last_underflow_log = 0.0

        self._stream = None
        self._in_sr = TARGET_SR
        self._out_sr = TARGET_SR
        self._out_channels = 2
        self._candidates = []

        self.output_mode = "discard"
        self.output_label = "Chưa khởi tạo"
        self.monitor_speakers = bool(monitor_speakers)
        self.muted = bool(muted)
        self.phone_streaming = False
        self.refresh_devices()

    def refresh_devices(self, reinit_portaudio=False):
        with self._lock:
            self._close_stream_locked()
            if reinit_portaudio:
                try:
                    sd._terminate()
                    sd._initialize()
                except Exception as exc:
                    LOG.warning("Khong the re-init PortAudio: %s", exc)
            candidates, mode, label = find_output_devices(self.monitor_speakers)
            self._candidates = candidates
            self.output_mode = mode
            self.output_label = label
            LOG.info("Thiet bi dau ra am thanh: [%s] %s", mode, label)

        if self.phone_streaming:
            self.ensure_stream(self._in_sr)

    def set_muted(self, muted: bool):
        self.muted = bool(muted)

    def _close_stream_locked(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def ensure_stream(self, in_sample_rate: int = TARGET_SR) -> bool:
        with self._lock:
            self._in_sr = in_sample_rate
            if self._stream is not None:
                return True
            if not self._candidates:
                return False

            for dev_idx, api_name, label in self._candidates:
                try:
                    dev_info = sd.query_devices(dev_idx)
                except Exception:
                    continue
                max_ch = int(dev_info.get("max_output_channels", 2))
                out_ch = 2 if max_ch >= 2 else 1
                rates = [in_sample_rate]
                def_sr = int(round(dev_info.get("default_samplerate", TARGET_SR)))
                if def_sr not in rates:
                    rates.append(def_sr)
                if 44100 not in rates:
                    rates.append(44100)
                extra = sd.WasapiSettings(auto_convert=True) if "WASAPI" in api_name else None

                for sr in rates:
                    for bs in (480, 0):
                        stream = None
                        try:
                            stream = sd.OutputStream(
                                device=dev_idx,
                                samplerate=sr,
                                channels=out_ch,
                                dtype="float32",
                                blocksize=bs,
                                latency=0.05,
                                extra_settings=extra,
                                callback=self._output_callback,
                            )
                            stream.start()
                            self._stream = stream
                            self._out_sr = sr
                            self._out_channels = out_ch
                            self.output_label = label
                            LOG.info(
                                "Mo OutputStream thanh cong: device=%s (%s) sr=%d ch=%d bs=%d lat=50ms",
                                dev_idx, api_name, sr, out_ch, bs,
                            )
                            return True
                        except Exception as exc:
                            if stream is not None:
                                try:
                                    stream.close()
                                except Exception:
                                    pass
                            LOG.warning(
                                "Thu mo OutputStream device=%s (%s) sr=%d bs=%d that bai: %s",
                                dev_idx, api_name, sr, bs, exc,
                            )
            LOG.error("Khong mo duoc OutputStream.")
            return False

    def start_phone_stream(self, in_sample_rate: int):
        with self._buf_lock:
            self._queue.clear()
            self._residual = np.empty(0, dtype=np.float32)
            self._primed = False
            self._need_fadein = True
            self.underflow_count = 0
        with self._lock:
            self._in_sr = in_sample_rate
            self.phone_streaming = True
        self.ensure_stream(in_sample_rate)

    def stop_phone_stream(self):
        with self._lock:
            self.phone_streaming = False
            self._close_stream_locked()
        with self._buf_lock:
            self._queue.clear()
            self._residual = np.empty(0, dtype=np.float32)
            self._primed = False

    def push_pcm_float(self, mono_samples: np.ndarray, in_sr: int):
        if self._stream is None or self.muted:
            return
        chunk = resample_mono(mono_samples, in_sr, self._out_sr) if in_sr != self._out_sr else mono_samples
        with self._buf_lock:
            self._queue.append(chunk)
            # Clock-drift guard: smoothly crossfade-merge the oldest 2 frames instead of hard-dropping!
            if len(self._queue) > self.HIGH_WATER_FRAMES:
                a = self._queue.popleft()
                b = self._queue.popleft()
                xf = min(64, len(a), len(b))
                if xf > 0:
                    w = np.linspace(0.0, 1.0, xf, dtype=np.float32)
                    merged = a.copy()
                    merged[-xf:] = a[-xf:] * (1.0 - w) + b[-xf:] * w
                    self._queue.appendleft(merged)
                else:
                    self._queue.appendleft(b)

    def _output_callback(self, outdata, frames, time_info, status):
        if status and getattr(status, "output_underflow", False):
            self.underflow_count += 1
            now = time.monotonic()
            if now - self._last_underflow_log > 2.0:
                self._last_underflow_log = now
                LOG.warning("Output underflow (total=%d)", self.underflow_count)

        if self.muted or not self.phone_streaming:
            with self._buf_lock:
                self._queue.clear()
                self._residual = np.empty(0, dtype=np.float32)
                self._primed = False
                self._need_fadein = True
            outdata.fill(0.0)
            return

        with self._buf_lock:
            if not self._primed:
                if len(self._queue) >= self.PRIME_FRAMES:
                    self._primed = True
                else:
                    self._need_fadein = True
                    outdata.fill(0.0)
                    return

            # Fast zero-concat path when chunk size matches exact callback frames (480)
            if len(self._residual) == 0 and self._queue and len(self._queue[0]) == frames:
                mono = self._queue.popleft().copy()
                if self._need_fadein:
                    n_fi = min(64, len(mono))
                    mono[:n_fi] *= np.linspace(0.0, 1.0, n_fi, dtype=np.float32)
                    self._need_fadein = False
            else:
                buf = self._residual
                while len(buf) < frames and self._queue:
                    chunk = self._queue.popleft()
                    buf = chunk if len(buf) == 0 else np.concatenate((buf, chunk))

                if len(buf) >= frames:
                    mono = buf[:frames].copy()
                    self._residual = buf[frames:]
                    if self._need_fadein:
                        n_fi = min(64, len(mono))
                        mono[:n_fi] *= np.linspace(0.0, 1.0, n_fi, dtype=np.float32)
                        self._need_fadein = False
                else:
                    mono = np.zeros(frames, dtype=np.float32)
                    if len(buf) > 0:
                        tail = buf.copy()
                        n_fo = min(64, len(tail))
                        tail[-n_fo:] *= np.linspace(1.0, 0.0, n_fo, dtype=np.float32)
                        mono[: len(tail)] = tail
                    self._residual = np.empty(0, dtype=np.float32)
                    self._primed = False
                    self._need_fadein = True

        # Transparent soft-knee limiter above 0.88 prevents harsh digital clipping at high phone Gain
        ax = np.abs(mono)
        over = ax > 0.88
        if np.any(over):
            mono[over] = np.sign(mono[over]) * (0.88 + 0.11 * np.tanh((ax[over] - 0.88) / 0.11))
        np.clip(mono, -0.99, 0.99, out=mono)

        if self._out_channels == 1:
            outdata[:, 0] = mono
        else:
            outdata[:, :] = mono[:, None]


class PhoneMicController:
    def __init__(self, cfg, force_no_speaker=False):
        self.cfg = cfg
        self.port = int(cfg.get("port", DEFAULT_PORT))
        self.adb_path = find_adb_path()
        monitor = False if force_no_speaker else bool(cfg.get("monitor_speakers", False))
        self.audio = AudioOutputEngine(monitor_speakers=monitor, muted=bool(cfg.get("muted", False)))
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
        self._tcp_thread = None
        self._adb_thread = None

    def set_on_change(self, cb):
        self.on_change_callback = cb

    def _notify_ui(self):
        cb = self.on_change_callback
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def start(self):
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.bind(("127.0.0.1", self.port))
        self._server_sock.listen(2)
        self._server_sock.settimeout(1.0)
        LOG.info("TCP Mic Server lang nghe tren 127.0.0.1:%d (ADB: %s)", self.port, self.adb_path)

        self._tcp_thread = threading.Thread(target=self._tcp_loop, daemon=True)
        self._tcp_thread.start()

        self._adb_thread = threading.Thread(target=self._adb_loop, daemon=True)
        self._adb_thread.start()

    def stop(self):
        self.stop_event.set()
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
        self.audio.stop_phone_stream()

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

                    self.audio.push_pcm_float(arr, sample_rate)

                    rms = float(np.sqrt(np.mean(arr * arr))) if len(arr) > 0 else 0.0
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
        rc, _, err = run_adb(self.adb_path, ["-s", serial, "reverse", f"tcp:{self.port}", f"tcp:{self.port}"])
        run_adb(self.adb_path, ["-s", serial, "reverse", "--remove", "tcp:27191"], timeout=4)
        if rc == 0:
            LOG.info("Da thiet lap adb reverse tcp:%d cho %s", self.port, serial)
        else:
            LOG.warning("adb reverse loi cho %s: %s", serial, err)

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
        flag = "auto_start" if start else "stop_mic"
        rc, out, err = run_adb(
            self.adb_path,
            ["-s", target, "shell", "am", "start", "-n", ANDROID_ACTIVITY, "--ez", flag, "true"],
        )
        LOG.info("Trigger phone mic (serial=%s start=%s) rc=%d", target, start, rc)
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

            self.stop_event.wait(1.5)


def draw_tray_icon(color_hex: str) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill="#000000", outline=color_hex, width=5)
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
        LOG.error("Khong the mo cong TCP %d: %s", controller.port, exc)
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

    def refresh_icon():
        ic = icon_holder.get("icon")
        if ic is None:
            return
        if controller.streaming:
            color = "#AAAAAA" if controller.audio.muted else "#FFFFFF"
        elif controller.connected_devices:
            color = "#888888"
        else:
            color = "#444444"
        ic.icon = draw_tray_icon(color)
        ic.title = f"PhoneMic PC\n{current_status_text()}\n{current_output_text()}"
        ic.update_menu()

    controller.set_on_change(refresh_icon)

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

    def on_toggle_autostart_phone(icon, item):
        new_val = not bool(cfg.get("auto_start_phone", True))
        cfg["auto_start_phone"] = new_val
        save_config(cfg)
        refresh_icon()

    def on_toggle_windows_autostart(icon, item):
        set_autostart(not is_autostart_enabled())
        refresh_icon()

    def on_refresh_audio(icon, item):
        controller.audio.refresh_devices(reinit_portaudio=True)
        refresh_icon()

    def on_open_log(icon, item):
        if os.path.exists(LOG_PATH):
            os.startfile(LOG_PATH)

    def on_exit(icon, item):
        controller.stop()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(current_status_text, None, enabled=False),
        pystray.MenuItem(current_output_text, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Bật mic trên điện thoại", on_start_phone, default=True),
        pystray.MenuItem("Tắt mic trên điện thoại", on_stop_phone),
        pystray.MenuItem(
            "Tắt tiếng (Mute)",
            on_toggle_mute,
            checked=lambda item: bool(cfg.get("muted", False)),
        ),
        pystray.Menu.SEPARATOR,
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
        pystray.MenuItem("Làm mới thiết bị âm thanh", on_refresh_audio),
        pystray.MenuItem("Mở file log", on_open_log),
        pystray.MenuItem("Thoát", on_exit),
    )

    icon = pystray.Icon("PhoneMicPC", draw_tray_icon("#444444"), "PhoneMic PC", menu)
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
        adb_path = controller.adb_path
        devs = list_connected_devices(adb_path)
        if not devs:
            print("[FAIL] Khong thay thiet bi ADB nao ket noi.")
            return 2

        serial, model = devs[0]
        print(f"[INFO] Thiet bi ADB: {model} ({serial})")
        if not controller.trigger_phone_mic(serial=serial, start=True):
            print("[FAIL] Khong the kich hoat MainActivity tren dien thoai.")
            return 3

        deadline = time.time() + 12.0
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
                    f"| Output={controller.audio.output_mode} ({controller.audio.output_label})"
                )
                return 0
            time.sleep(0.2)

        print(f"[FAIL] Het thoi gian cho nhung chi nhan duoc {controller.frames_received} khung PCM.")
        return 4
    finally:
        controller.stop()


def main():
    parser = argparse.ArgumentParser(description="PhoneMic PC - Pure Low-Latency ADB Live Mic")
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
