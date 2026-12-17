# iPhone-PC - Transfer Files over Wi-Fi from iPhone to Windows and backwards

Send photos and videos from your iPhone to your computer, and back, over your home Wi-Fi. No cable, no iTunes, no App Store app and no cloud.

<img width="1280" height="640" alt="iphone_to_pc_banner" src="https://github.com/user-attachments/assets/5868ac14-293b-4cea-9fd0-b840898c5072" />

## What it does

- **iPhone → PC:** select photos/videos in the Photos app, tap **Share → "Copy to computer"** (or use the built-in Safari page), and the files appear in a folder on your computer (`Pictures/iPhone`).
- **PC → iPhone:** put photos/videos in a folder on your computer and save them straight into the iPhone's Photos app from Safari.
- **HEIC → JPEG** conversion happens automatically and keeps the original date and EXIF data. You can keep the original HEIC too if you want.
- **Skips duplicates:** files already on the computer are not sent again, so you can safely re-send a large selection after an interruption.
- Optional **HEVC → H.264** video conversion for older players (needs ffmpeg).
- Optional **password** so only you can send files.

## How it works

A small Python receiver (`photo_receiver.py`) runs on your computer (Windows or Linux). The iPhone talks to it through a web page in Safari or an iOS Shortcut in the Share menu. Nothing has to be installed on the phone, and it works on iOS 17.2.1+.

> ⚠️ **Your iPhone and your computer must be on the same Wi-Fi network** (the same local network). The transfer never leaves your home network.

## Quick start

- **Windows:** double-click `start_windows.bat`. Python is installed automatically if needed.
- **Linux:** run `./start_linux.sh`.

Then open the address shown in the window (e.g. `http://192.168.1.50:8765/`) in Safari on your iPhone.

## Demo

https://github.com/user-attachments/assets/60be7b0f-8ac9-4223-8297-09aa5ade8bb4

---

📖 **For full setup instructions (Safari page, Share-menu Shortcut, sending files back to the iPhone, options and troubleshooting), see [instructions.md](instructions.md).**

