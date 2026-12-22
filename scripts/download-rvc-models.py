import os
import sys
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RVC_DIR = os.path.join(BASE_DIR, "models", "rvc")
VOICES_DIR = os.path.join(RVC_DIR, "voices")

MODELS = [
    {
        "name": "contentvec_768l12.onnx",
        "dest": os.path.join(RVC_DIR, "contentvec_768l12.onnx"),
        "min_bytes": 300_000_000,
        "urls": [
            "https://huggingface.co/TigreGotico/voiceclonnx-rvc/resolve/main/contentvec_768l12.onnx",
            "https://huggingface.co/NaruseMioShirakana/MoeSS-SUBModel/resolve/main/vec-768-layer-12.onnx",
        ],
    },
    {
        "name": "rmvpe.onnx",
        "dest": os.path.join(RVC_DIR, "rmvpe.onnx"),
        "min_bytes": 300_000_000,
        "urls": [
            "https://huggingface.co/TigreGotico/voiceclonnx-rvc/resolve/main/rmvpe.onnx",
            "https://huggingface.co/NaruseMioShirakana/MoeSS-SUBModel/resolve/main/RMVPE.onnx",
        ],
    },
    {
        "name": "tsukuyomi_v2_40k.onnx",
        "dest": os.path.join(VOICES_DIR, "tsukuyomi_v2_40k.onnx"),
        "min_bytes": 40_000_000,
        "urls": [
            "https://huggingface.co/wok000/vcclient_model/resolve/main/rvc_v2_alpha/tsukuyomi-chan/tsukuyomi_v2_40k_e100_simple.onnx",
        ],
    },
    {
        "name": "amitaro_v2_40k.onnx",
        "dest": os.path.join(VOICES_DIR, "amitaro_v2_40k.onnx"),
        "min_bytes": 40_000_000,
        "urls": [
            "https://huggingface.co/wok000/vcclient_model/resolve/main/rvc_v2_alpha/amitaro/amitaro_v2_40k_e100_simple.onnx",
        ],
    },
    {
        "name": "tokina_shigure_v2_40k.onnx",
        "dest": os.path.join(VOICES_DIR, "tokina_shigure_v2_40k.onnx"),
        "min_bytes": 40_000_000,
        "urls": [
            "https://huggingface.co/wok000/vcclient_model/resolve/main/rvc_v2_alpha/tokina_shigure/tokina_shigure_v2_40k_e100_simple.onnx",
        ],
    },
]


def download_file(url: str, dest: str) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "PhoneMicDeck-Downloader/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length", "0") or "0")
        got = 0
        last_pct = -1
        with open(tmp, "wb") as f:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if total > 0:
                    pct = int(got * 100 / total)
                    if pct >= last_pct + 10 or pct == 100:
                        last_pct = pct
                        print(f"    {pct:3d}% ({got/(1024*1024):.1f}/{total/(1024*1024):.1f} MB)", flush=True)
                elif got % (25 * 1024 * 1024) < 1024 * 1024:
                    print(f"    {got/(1024*1024):.1f} MB...", flush=True)
    os.replace(tmp, dest)


def main() -> int:
    os.makedirs(VOICES_DIR, exist_ok=True)
    ok_all = True
    for item in MODELS:
        name = item["name"]
        dest = item["dest"]
        min_bytes = item["min_bytes"]
        if os.path.exists(dest) and os.path.getsize(dest) >= min_bytes:
            print(f"[SKIP] {name} already exists ({os.path.getsize(dest)/(1024*1024):.1f} MB)")
            continue
        done = False
        for url in item["urls"]:
            print(f"[GET] {name} <- {url}", flush=True)
            try:
                download_file(url, dest)
                sz = os.path.getsize(dest)
                if sz < min_bytes:
                    raise RuntimeError(f"File too small ({sz} bytes < {min_bytes})")
                print(f"[OK] {name} ({sz/(1024*1024):.1f} MB)", flush=True)
                done = True
                break
            except Exception as exc:
                print(f"[WARN] Failed {url}: {exc}", flush=True)
                part = dest + ".part"
                if os.path.exists(part):
                    try:
                        os.remove(part)
                    except OSError:
                        pass
        if not done:
            print(f"[FAIL] Could not download {name}", flush=True)
            ok_all = False
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
