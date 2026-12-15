import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import wave

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
SOUNDS_DIR = os.path.join(ROOT_DIR, "sounds")
CATALOG_PATH = os.path.join(SOUNDS_DIR, "sounds_catalog.json")


def find_ffmpeg():
    ff = shutil.which("ffmpeg")
    if ff and os.path.exists(ff):
        return ff
    winget_ff = os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Microsoft",
        "WinGet",
        "Links",
        "ffmpeg.exe",
    )
    if winget_ff and os.path.exists(winget_ff):
        return winget_ff
    return None


def is_valid_wav(path):
    if not os.path.exists(path) or os.path.getsize(path) < 256:
        return False
    try:
        with wave.open(path, "rb") as wf:
            return wf.getnchannels() == 1 and wf.getframerate() == 48000 and wf.getsampwidth() == 2 and wf.getnframes() > 0
    except Exception:
        return False


def get_wav_duration_ms(path):
    with wave.open(path, "rb") as wf:
        return int(round(wf.getnframes() * 1000.0 / wf.getframerate()))


def process_entry(entry, ffmpeg_path, force=False):
    pad_id = entry["id"]
    cat = entry["category"]
    url = entry["url"]
    out_dir = os.path.join(SOUNDS_DIR, cat)
    os.makedirs(out_dir, exist_ok=True)
    out_wav = os.path.join(out_dir, f"{pad_id}.wav")

    if not force and is_valid_wav(out_wav):
        return True, pad_id, get_wav_duration_ms(out_wav), "cached"

    tmp_fd, tmp_mp3 = tempfile.mkstemp(suffix=".mp3")
    os.close(tmp_fd)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp, open(tmp_mp3, "wb") as f:
            f.write(resp.read())

        cmd = [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            tmp_mp3,
            "-ac",
            "1",
            "-ar",
            "48000",
            "-sample_fmt",
            "s16",
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-t",
            "7",
            out_wav,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0 or not is_valid_wav(out_wav):
            err = res.stderr.strip() or f"ffmpeg exit {res.returncode}"
            return False, pad_id, 0, err
        return True, pad_id, get_wav_duration_ms(out_wav), "downloaded"
    except Exception as exc:
        return False, pad_id, 0, str(exc)
    finally:
        if os.path.exists(tmp_mp3):
            try:
                os.remove(tmp_mp3)
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description="Download and normalize Valorant & Meme sounds")
    parser.add_argument("--force", action="store_true", help="Re-download and re-encode all clips")
    args = parser.parse_args()

    os.makedirs(os.path.join(SOUNDS_DIR, "custom"), exist_ok=True)
    ffmpeg_path = find_ffmpeg()
    if not ffmpeg_path:
        print("[ERROR] ffmpeg.exe not found in PATH or WinGet Links.")
        return 1

    with open(CATALOG_PATH, "r", encoding="utf-8") as f:
        catalog = json.load(f)

    ok_count = 0
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(process_entry, entry, ffmpeg_path, args.force) for entry in catalog]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda x: x[1])
    for ok, pad_id, dur_ms, info in results:
        if ok:
            ok_count += 1
            print(f"[OK]   {pad_id:<22} {dur_ms:>5} ms  ({info})")
        else:
            print(f"[FAIL] {pad_id:<22} {info}")

    print(f"\nSummary: {ok_count}/{len(catalog)} clips ready.")
    return 0 if ok_count >= 20 else 2


if __name__ == "__main__":
    sys.exit(main())
