# PhoneMic Deck v2.0

Biến điện thoại Android kết nối **USB ADB** thành **Micro Live (48 kHz PCM, độ trễ thấp)** kết hợp **Stream Deck Soundboard** (bấm nút trên điện thoại để phát thẳng tiếng **Valorant Agent Ults**, **Fake Spike**, **Meme hài hước** và **âm thanh tùy chỉnh** vào micro ảo của máy tính để troll bạn bè khi chơi game / Discord / Zoom).

---

## Tải về cài đặt sẵn (Releases)

Tải trực tiếp bộ cài đặt đã đóng gói tại trang **[GitHub Releases](https://github.com/Johnong55/PhoneMic-Deck/releases/latest)**:
1. **`PhoneMicDeck-v2.0.0.apk`** — Cài lên điện thoại Android (Android 10+).
2. **`PhoneMicDeck-PC-Windows-v2.0.0.zip`** — Giải nén trên Windows, giải nén xong chạy **`Setup-Windows.bat`** (tự cài thư viện Python, thiết lập Auto-On cùng Windows, cài VB-Cable nếu chưa có, và bật khay hệ thống).

---

## Tính năng nổi bật

- **Live Mic 48 kHz qua USB ADB:** Thu âm trực tiếp không qua Wi-Fi nên ổn định và độ trễ cực thấp, hỗ trợ 3 chế độ (`Đàm thoại` lọc ồn, `Tiêu chuẩn`, `Raw`) + chỉnh Gain (`0.5x – 3.0x`) + Mute nhanh.
- **Voice Changer đổi giọng Nam → Nữ Việt / Bánh Bèo / Anime thời gian thực (`pc-app/voice_changer.py`):**
  - Sử dụng lõi **Praat TD-PSOLA (`praat-parselmouth` `Change gender`)** kết hợp chuỗi EQ giọng nữ (High-Pass cắt ù trầm, cắt `420 Hz` tiếng cổ nam, boost `2.8 kHz` tươi sáng và `5.2 kHz` hơi mềm mại "bánh bèo").
  - Xử lý mượt chỉ **`~3–4.5 ms`** mỗi khung `50 ms` trên CPU (`< 9%` 1 nhân Ryzen, **không cần GPU NVIDIA**).
  - 6 preset bấm nhanh ngay trên điện thoại / Web UI / System Tray: `Giọng Gốc`, **`Gái Bánh Bèo`** (`250Hz | 1.27x`), **`Gái VN Tự Nhiên`** (`228Hz | 1.22x`), `Anime Cute` (`278Hz | 1.33x`), `Loli / Chibi` (`315Hz | 1.40x`), `Quỷ Trầm` (`78Hz | 0.82x`), kèm thanh kéo tinh chỉnh tay **Pitch**, **Formant** và **Nghe thử giọng đã đổi**.
- **Giao diện 1 màn hình đơn sắc đen–trắng (`◐`):** Chuyển tức thì giữa **Giấy đen mực trắng** và **Giấy trắng mực đen**, hỗ trợ xoay ngang thành 5 cột (như Elgato Stream Deck), tự giữ sáng màn hình khi mở app.
- **Stream Deck trên điện thoại & Web UI (`http://127.0.0.1:27191/`):**
  - **💥 18 âm thanh Valorant (`sounds/valorant`):** Raze (*Fire in the hole!*), Jett (*Watch this!*), Sova (*Nowhere to run!*), Reyna (*The hunt begins!*), Brimstone, Sage, Chamber, Phoenix, Viper, Omen TP, Yoru, Neon, Gekko, Iso, **Fake Spike Defuse**, **Fake Spike Plant**, **ACE**, **Revive Me Jett**.
  - **😂 12 Meme hài (`sounds/memes`):** Vine Boom, Bruh, Emotional Damage, Sad Violin, MLG Airhorn, Bonk, Reverb Fart, HUH? Cat, Among Us SUS, Mission Failed, Crickets, Nani?!
  - **📁 Âm thanh tùy chỉnh (`sounds/custom`):** Thả file `.wav` / `.mp3` / `.ogg` vào `sounds/custom` hoặc upload trực tiếp trên Web Stream Deck.
- **Mixer thời gian thực trên PC:**
  - Trộn trực tiếp **Giọng nói thật + SFX Soundboard** vào micro ảo **`CABLE Input (VB-Audio Virtual Cable)`** (ưu tiên DirectSound).
  - Hỗ trợ **SFX Monitor** riêng giúp bạn nghe được tiếng Meme/Ult trên tai nghe mà **không bị vọng ngược giọng mic của chính mình**.
- **Auto-On hoàn toàn:**
  - **PhoneMic Deck PC** tự khởi động cùng Windows (`HKCU\...\Run`) và nằm gọn ở System Tray.
  - Mỗi khi cắm cáp USB điện thoại (đã bật USB Debugging), PC tự mở `adb reverse` (`27190` & `27191`) và tự bật app trên điện thoại.

---

## Hướng dẫn cài đặt nhanh (từ file Release)

### Trên Windows
1. Tải và giải nén `PhoneMicDeck-PC-Windows-v2.0.0.zip`.
2. Nhấn đúp **`Setup-Windows.bat`**.
3. Nếu trình cài đặt **VB-Audio Virtual Cable** mở ra, bấm **Yes** (UAC) → **Install Driver** (sau đó chuột phải icon **PhoneMic PC** ở System Tray → **Làm mới thiết bị âm thanh**).
4. Trong **Discord / Valorant Voice / OBS / Zoom**, chọn thiết bị Input (Microphone) là **`CABLE Output (VB-Audio Virtual Cable)`**.

### Trên điện thoại Android
1. Bật **USB Debugging** trong *Developer Options*.
2. Cài file **`PhoneMicDeck-v2.0.0.apk`** (hoặc chạy `adb install -r PhoneMicDeck-v2.0.0.apk`).
3. Cắm cáp USB vào máy tính → app tự mở → chọn tab **💥 Valorant** / **😂 Meme** và bấm để troll bạn bè!

---

## Build từ mã nguồn (Developer)

### Yêu cầu
- Python 3.10+ (`pip install -r requirements.txt`)
- `ffmpeg` (để tải & chuẩn hóa âm lượng soundboard)
- Android SDK (`build-tools/35.0.1`, `platforms/android-35`) + JDK 11+ + `adb`

### Các lệnh build
```powershell
# 1. Tải và chuẩn hóa toàn bộ 30 file âm thanh Valorant & Meme
python scripts\download-sounds.py

# 2. Build, ký và cài APK lên điện thoại đang cắm ADB
powershell -NoProfile -ExecutionPolicy Bypass -File android-app\build-and-install.ps1

# 3. Chạy thử nghiệm end-to-end (PC + ADB + Soundboard)
python pc-app\phonemic_pc.py --self-test

# 4. Bật tự khởi động cùng Windows & mở System Tray
python pc-app\phonemic_pc.py --install-autostart
.\Start-PhoneMicPC.bat
```
