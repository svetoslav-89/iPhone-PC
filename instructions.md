# iPhone → computer over Wi-Fi

Select photos/videos in **Photos** → **Share** (bottom left) → **"Copy to computer"** → the files appear in a folder on your computer. HEIC photos are converted to **JPEG** automatically, keeping their date and EXIF data.

It also works the other way: from the computer into the iPhone's Photos (see "From the computer to the iPhone").

There are two parts:

1. **Receiver on the computer** (`photo_receiver.py`). It runs on Windows and Linux.
2. **On the iPhone**, either open a web page in Safari (easiest, no setup) or create a Shortcut that shows up in the Share menu. Both work on iOS 17.2.1+ (iPhone 13, 14 and newer). Neither needs the App Store or a developer account.

---

## 1. The computer

### Windows
1. No need to install Python manually – `start_windows.bat` installs it automatically on first run (via winget). If winget is missing, python.org opens – tick **"Add python.exe to PATH"** there.
2. Copy the `iphone_to_pc_en` folder to the computer and double-click **`start_windows.bat`**.
3. If Windows Firewall asks, click **Allow** for **Private networks**.

### Linux
```bash
cd iphone_to_pc_en
./start_linux.sh
```
If you use `ufw`, run `sudo ufw allow 8765:8766/tcp`.

### What you'll see
```
 Address for the iPhone Shortcut:
     http://192.168.1.50:8765/upload
 Or open in Safari on the iPhone:
     http://192.168.1.50:8765/
```
Files are saved to **Pictures\iPhone** (Windows) or **~/Pictures/iPhone** (Linux).

> Tip: in your router, give the computer a fixed IP address (DHCP reservation) so the address doesn't change.

### Options
| Option | What it does |
|---|---|
| `--dest "D:\Photos"` | save to a different folder |
| `--port 9000` | use a different port |
| `--keep-heic` | also keep the original HEIC next to the JPEG |
| `--convert-video` | convert HEVC videos to H.264 MP4 for older players (needs `ffmpeg`) |
| `--quality 95` | JPEG quality (default 92) |
| `--token secret` | require a password (see the end) |
| `--outbox "D:\For phone"` | folder with photos to send to the iPhone |
| `--https-port 8767` | port of the secure address (default 8766) |
| `--lang bg` | Bulgarian interface |

Example: `start_windows.bat --dest "D:\Photos" --keep-heic`

---

## 2a. iPhone: via Safari (easiest)

1. On the iPhone, open the address in Safari, e.g. `http://192.168.1.50:8765/` (without `/upload`).
2. Tap **Choose photos / videos**, select as many as you want and tap **Add**.
3. Wait. The iPhone first prepares all selected files, which takes about 2–3 minutes for 500+ files. Then the transfer starts with a progress counter.

Files already on the computer are skipped. If some files fail, select the same ones (or all) again and only the missing ones will be sent.

> Tip: Share → **Add to Home Screen** makes the page open like an app.

---

## 2b. iPhone: Shortcut in the Share menu (one-time, ~2 minutes)

Open the built-in **Shortcuts** app.

1. Tap **+** (top right). Tap the name at the top and rename it to **Copy to computer**.
2. Tap **ⓘ** (bottom), turn on **Show in Share Sheet**, then tap **Done**.
3. In the first row ("Receive **Any** input from **Share Sheet**"), tap **Any** and keep only **Images** and **Media** ticked.
4. Search for the **Repeat with Each** action and add it. Its input must be **Shortcut Input**.
5. Search for **Get Contents of URL** and drop it **inside** the Repeat (before "End Repeat").
   - Set the URL to the address from the computer, e.g. `http://192.168.1.50:8765/upload`
   - Tap the **›** arrow for more options:
     - **Method:** `POST`
     - **Headers** → **Add new header**: Key = `X-Filename`. For Value, tap → choose the **Repeat Item** variable, tap it again and choose **Name**.
     - **Request Body:** `File`, with File = **Repeat Item**.
6. After **End Repeat**, add **Show Notification** with the text `Copied to computer ✅`.
7. Tap **Done**.

When you're done it should look like this:
```
Receive Images and Media from Share Sheet
Repeat with each item in Shortcut Input
    Get contents of http://192.168.1.50:8765/upload
        Method: POST
        Headers: X-Filename = Repeat Item › Name
        Request Body: File = Repeat Item
End Repeat
Show notification "Copied to computer ✅"
```

**Usage:** Photos → **Select** → pick photos → **Share** → scroll down → **Copy to computer**. The first time, iOS asks for permission to connect and to access the local network. Tap **Allow / Always Allow**.

> The Share menu has a memory limit, so for very large selections or long videos use the Safari method.

---

## From the computer to the iPhone (📥 To iPhone)

You can save photos and videos from the computer straight into the iPhone's Photos.

**One-time setup (about 1 minute).** Safari only allows saving to Photos over a secure connection (https). So the receiver also runs a secure address (`https://…:8766/`), and the phone has to trust the computer once:

1. On the iPhone, open the normal address `http://192.168.1.50:8765/` in Safari and tap the **📥 To iPhone** tab.
2. Tap **Download the certificate** → **Allow** → **Close**.
3. Go to Settings → **Profile Downloaded** (at the top) → **Install**. If it isn't there, go to Settings → General → **VPN & Device Management**.
4. Go to Settings → General → About → **Certificate Trust Settings** and turn on **iPhone to PC**.
5. Open the secure address shown on the page and in the receiver window, e.g. `https://192.168.1.50:8766/`, and bookmark it.

> The certificate is only valid for home-network addresses (10.x, 192.168.x, etc.), never for real websites. To remove it, go to Settings → General → VPN & Device Management → the profile → Remove.

**Usage:**
1. On the computer, put photos/videos in **Pictures\ToPhone** (Windows) or **~/Pictures/ToPhone** (Linux). Subfolders are fine. Use `--outbox "D:\For phone"` for a different folder.
2. On the iPhone, open the secure address → **📥 To iPhone** → **🔄 Refresh**.
3. Tap photos to select them, or tap **Select new** to select everything not saved yet.
4. Tap **⬇️ Prepare**, then **💾 Save to iPhone**. In the menu choose **Save … Images**.

Up to 25 files (or 300 MB) go at a time. If you selected more, tap **Prepare** again after saving. Saved items are marked 💾 and dimmed.

---

## Troubleshooting

| Problem | Solution |
|---|---|
| "Could not connect to the server" | Check that the phone and computer are on the same Wi-Fi and that the receiver is running. Allow it in the firewall (see section 1). On the iPhone, go to Settings → Privacy & Security → **Local Network** and make sure Shortcuts/Safari is enabled. |
| The address changed | Read the new address in the receiver window and update the Shortcut (or set a fixed IP). |
| `.heic` files are left over | `pillow-heif` is not installed. Delete the `.venv` folder and run the start file again. |
| I select hundreds of files in Safari, tap "Add" and nothing happens for a while | The iPhone first prepares all selected files and only then hands them to the page. For 500+ files this takes 2–3 minutes. Just wait. |
| The page shows ⚠️ "the iPhone could not prepare this file" | With large selections the iPhone sometimes fails to prepare some files. Select the same photos (or all) again. Files already transferred are skipped and only the missing ones are sent. |
| Safari says the connection is not secure (https address) | The certificate setup isn't finished. Usually step 4 (Certificate Trust Settings) is missing. |
| New computer, or the `.iphone_to_pc` folder was deleted | The receiver created a new certificate. Remove the old profile from the iPhone and repeat the setup. |
| A video won't play on an older computer | Start the receiver with `--convert-video` (needs ffmpeg), or install VLC. |

## Password (optional)
Anyone on the same Wi-Fi can send files to the receiver, but only into the chosen folder. To prevent that, start it with `--token mypassword`:
- **Safari:** open `http://192.168.1.50:8765/?token=mypassword`
- **Shortcut:** add a second header, `X-Token` = `mypassword`
