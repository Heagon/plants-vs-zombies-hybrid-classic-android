# Plants vs. Zombies: Hybrid Classic `v3.20.1` — Build `B.0.6` (All-in-One `CN · EN · VI`)

Unified **All-in-One (`简体中文` + `English` + `Tiếng Việt`)** standalone Android release of **Plants vs. Zombies: Hybrid Classic v3.20.1** (*植物大战僵尸杂交版经典版* by **[潜艇伟伟迷](https://space.bilibili.com/97213827)** · [pvzhe.com](https://pvzhe.com)) under `com.pvzh.cls` (`versionCode: 3201`).

> Release Tag: **[`v3.20.1-B.0.6`](https://github.com/Heagon/plants-vs-zombies-hybrid-classic-android/releases/tag/v3.20.1-B.0.6)** · Full build history: **[`CHANGELOG.md`](https://github.com/Heagon/plants-vs-zombies-hybrid-classic-android/blob/main/CHANGELOG.md)**

---

## What's New in `B.0.6` · Điểm Mới Trên Bản `B.0.6`

- **Single Unified All-in-One APK (`简体中文` · `English` · `Tiếng Việt`):** Combines all three editions into one standalone APK (`PvZ-Hybrid-Classic-3.20.1-CN-EN-VI-B.0.6.apk`, `497.25 MiB` / `521.4 MB`), saving ~700 MB vs. three separate ~388 MiB APKs while keeping all `OPT 1–13` optimizations (`30/60/90/120 FPS` selector + `100.00 Hz` speed parity, `gdi42` O(1) Glyph Atlas), `3,309` property + `1,038` EXE strings, `171` UI textures per language, and the draggable **`PAD`** touch-control toolbar.
- **In-Game `MENU` (Options) 2-Step Language Switch with Non-Destructive Cancel (`cave_fixes.S` + `PvZBootstrapActivity`):**
  - Removed `ExitProcess(0)` from `_options_language_click` in `cave_fixes.S` so opening the language picker never kills Wine prematurely.
  - Clicking the active-language button (`Ngôn ngữ: Tiếng Việt` / `Language: English` / `语言：简体中文`) inside **Options** pops up Android **Popup 1** (3 languages with `✓` on active + Cancel) -> **Popup 2 (Confirm / Cancel)** over the running Wine game via `PvZBootstrapActivity`'s `switch_lang.txt` watcher.
  - **Cancel / HỦY** keeps `PlantsVsZombies.exe` running untouched; **Confirm / XÁC NHẬN** calls `XServerDisplayActivity.exit()` via reflection for a clean auto-relaunch into the selected language with **zero Android BAL abort**.
- **Clean Touch UI:** Zero floating language pill — only the **`PAD`** control toolbar remains for quick hotkeys & FPS selection.
- **100% Save-Safe Upgrade (`adb install -r`):** Same `com.pvzh.cls`, `versionCode: 3201`, and unified Release Keystore — keeps `yourdata/` saves (`Player!`) intact.
- **Hardware QA Verified (`TECNO LG8n`, Android 12):** Verified `Ngôn ngữ: Tiếng Việt` -> Popup 1 -> Popup 2 -> `HỦY` (Wine process stayed alive) -> `XÁC NHẬN` clean auto-relaunch into `PvZ Hybrid Cls EN v3.20.1` (`Language: English`), `PAD` intact, `0` crashes.

## Checksum & File Info

| File | Exact Byte Size | Size | SHA-256 |
| :--- | :---: | :---: | :--- |
| `PvZ-Hybrid-Classic-3.20.1-CN-EN-VI-B.0.6.apk` | `521,406,824` B | `497.25 MiB` (`521.4 MB`) | `53704479a51bd23527af1fbf3559c671647a7b7e2893597631d4351d92b9ce2a` |

- **Unified Signing Certificate SHA-256:** `0240760843400889e49e0030ea741eace8e6e97d64b47c560d609438943339f2`

## Credits & Official Sources · Ghi Công & Bản Quyền

- **Full Attribution & Official Sources:** [`CREDITS.md`](https://github.com/Heagon/plants-vs-zombies-hybrid-classic-android/blob/main/CREDITS.md)
- **Original Mod (*PvZ Hybrid Classic* / 植物大战僵尸杂交版经典版):** **潜艇伟伟迷 (Qianting Weiweimi)** ([Official Bilibili](https://space.bilibili.com/97213827) · [Official Hybrid Page](https://www.pvzhe.com/hybrid) · [pvzhe.com](https://pvzhe.com)) and in-game credited contributors (`小小咩MS`, `AXH弦`, `一只吴铭仕哒`, `沉默寡言白河愁`).
- **Localization (`EN`/`VI`), Engine Optimization & Standalone Android Packaging:** **Heagon** (<https://github.com/Heagon>).
- **Compatibility Shell & Open-Source Tooling:** [Winlator](https://github.com/brunodev85/winlator) (`Box64` · `Wine`), [MinGW-w64 / w64devkit](https://github.com/skeeto/w64devkit), [fontTools](https://github.com/fonttools/fonttools), [Pillow](https://python-pillow.org/), [Liberation Fonts](https://github.com/liberationfonts/liberation-fonts), [Apktool](https://apktool.org/), [uber-apk-signer](https://github.com/patrickfav/uber-apk-signer), [Zstandard](https://github.com/facebook/zstd).
- **Trademark & Non-Commercial Disclaimer:** *Plants vs. Zombies* is a registered trademark of **Electronic Arts Inc. (EA) / PopCap Games** (<https://www.ea.com/games/plants-vs-zombies>). This project is **100% free, ad-free, and non-commercial** — never pay for this APK.
