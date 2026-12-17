#!/usr/bin/env python3
"""
iPhone -> PC photo/video receiver (Windows + Linux).

Runs a small HTTP server on your computer. An iPhone on the same Wi-Fi sends
photos/videos to it (via an iOS Shortcut in the Share sheet, or via Safari).
HEIC/HEIF photos are converted to JPEG automatically (EXIF/date preserved).

Usage:
    python photo_receiver.py                      # save to ~/Pictures/iPhone, port 8765
    python photo_receiver.py --dest D:\\Photos     # other folder
    python photo_receiver.py --port 9000
    python photo_receiver.py --keep-heic          # also keep the original .heic
    python photo_receiver.py --convert-video      # HEVC .mov -> H.264 .mp4 (needs ffmpeg)
    python photo_receiver.py --token SECRET       # require header X-Token: SECRET
"""

import argparse
import datetime as _dt
import html
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

try:
    from PIL import Image
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover - depends on installed packages
    HEIF_OK = False

CHUNK = 1024 * 1024
CONFIG = {}
_name_lock = threading.Lock()
_manifest_lock = threading.Lock()
_manifest = None  # {"name|size": saved_file}


def manifest_key(name, size):
    return f"{unquote(name or '').strip().lower()}|{int(size)}"


def manifest_load():
    global _manifest
    if _manifest is None:
        try:
            with open(os.path.join(CONFIG["dest"], ".received.json"), encoding="utf-8") as f:
                _manifest = json.load(f)
        except Exception:
            _manifest = {}
    return _manifest


def manifest_has(name, size):
    with _manifest_lock:
        saved = manifest_load().get(manifest_key(name, size))
        return bool(saved) and os.path.exists(os.path.join(CONFIG["dest"], saved))


def manifest_add(name, size, saved):
    if not name:
        return
    with _manifest_lock:
        m = manifest_load()
        m[manifest_key(name, size)] = saved
        path = os.path.join(CONFIG["dest"], ".received.json")
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- helpers

def lan_ips():
    ips = []
    try:
        # No packet is sent: connect() on UDP only picks the outgoing interface.
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips or ["127.0.0.1"]


def sniff(path):
    """Return (kind, extension) from the file's magic bytes."""
    with open(path, "rb") as f:
        head = f.read(32)
    if head[:3] == b"\xff\xd8\xff":
        return "image", ".jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image", ".png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image", ".gif"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"):
            return "heif", ".heic"
        if brand in (b"avif", b"avis"):
            return "heif", ".avif"
        if brand == b"qt  ":
            return "video", ".mov"
        return "video", ".mp4"
    return "other", ""


def safe_stem(name):
    name = unquote(name or "").replace("\\", "/").split("/")[-1]
    stem = os.path.splitext(name)[0]
    stem = re.sub(r"[^\w\-. ]", "_", stem, flags=re.UNICODE).strip(" .")
    return stem[:100] or _dt.datetime.now().strftime("IMG_%Y%m%d_%H%M%S")


def unique_path(folder, stem, ext):
    with _name_lock:
        cand = os.path.join(folder, stem + ext)
        i = 1
        while os.path.exists(cand):
            cand = os.path.join(folder, f"{stem}_{i}{ext}")
            i += 1
        open(cand, "wb").close()  # reserve the name
        return cand


def exif_datetime(img):
    try:
        exif = img.getexif()
        val = exif.get_ifd(0x8769).get(36867) or exif.get(306)
        if val:
            return _dt.datetime.strptime(str(val).strip("\x00 "), "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass
    return None


def set_mtime(path, when):
    if when:
        ts = time.mktime(when.timetuple())
        os.utime(path, (ts, ts))


def heif_to_jpeg(src, dst):
    img = Image.open(src)
    when = exif_datetime(img)
    exif = img.info.get("exif")
    icc = img.info.get("icc_profile")
    if img.mode != "RGB":
        img = img.convert("RGB")
    kwargs = {"quality": CONFIG["quality"], "optimize": True}
    if exif:
        kwargs["exif"] = exif
    if icc:
        kwargs["icc_profile"] = icc
    img.save(dst, "JPEG", **kwargs)
    set_mtime(dst, when)


def video_codec(path):
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=60)
        return out.stdout.strip()
    except Exception:
        return None


def hevc_to_h264(src, dst):
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", src,
           "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
           "-c:v", "libx264", "-crf", "20", "-preset", "medium", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst]
    subprocess.run(cmd, check=True)


def process(tmp, orig_name):
    """Move a received temp file to its final place, converting if needed."""
    dest = CONFIG["dest"]
    stem = safe_stem(orig_name)
    kind, ext = sniff(tmp)
    if not ext:
        ext = os.path.splitext(unquote(orig_name or ""))[1].lower()[:10] or ".bin"

    if kind == "heif":
        if HEIF_OK:
            jpg = unique_path(dest, stem, ".jpg")
            try:
                heif_to_jpeg(tmp, jpg)
                if CONFIG["keep_heic"]:
                    shutil.move(tmp, unique_path(dest, stem, ext))
                else:
                    os.remove(tmp)
                return jpg
            except Exception as e:
                os.remove(jpg)
                log(f"  ! HEIC conversion failed ({e}); keeping original")
        else:
            log("  ! pillow-heif not installed - cannot convert HEIC, keeping original")

    if kind == "video" and CONFIG["convert_video"] and shutil.which("ffmpeg"):
        if video_codec(tmp) in ("hevc", "h265"):
            mp4 = unique_path(dest, stem, ".mp4")
            try:
                hevc_to_h264(tmp, mp4)
                os.remove(tmp)
                return mp4
            except Exception as e:
                os.remove(mp4)
                log(f"  ! video conversion failed ({e}); keeping original")

    final = unique_path(dest, stem, ext)
    shutil.move(tmp, final)
    return final


# ---------------------------------------------------------------- PC -> iPhone

IMG_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".heic": "image/heic",
             ".heif": "image/heif", ".gif": "image/gif", ".webp": "image/webp"}
VID_TYPES = {".mov": "video/quicktime", ".mp4": "video/mp4", ".m4v": "video/x-m4v"}
_thumb_cache = {}
_thumb_lock = threading.Lock()


def outbox_list():
    root = CONFIG["outbox"]
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in filenames:
            if fn.startswith("."):
                continue
            ext = os.path.splitext(fn)[1].lower()
            mime = IMG_TYPES.get(ext) or VID_TYPES.get(ext)
            if not mime:
                continue
            full = os.path.join(dirpath, fn)
            st = os.stat(full)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append({"p": rel, "n": fn, "s": st.st_size, "m": int(st.st_mtime), "t": mime,
                        "k": "video" if ext in VID_TYPES else "image"})
    out.sort(key=lambda x: (-x["m"], x["p"]))
    return out


def outbox_path(rel):
    """Map a URL path to a file inside the outbox; None if it escapes it."""
    root = os.path.realpath(CONFIG["outbox"])
    full = os.path.realpath(os.path.join(root, unquote(rel)))
    if os.path.commonpath([root, full]) != root or not os.path.isfile(full):
        return None
    return full


def make_thumb(full):
    st = os.stat(full)
    key = (full, st.st_mtime, st.st_size)
    with _thumb_lock:
        if key in _thumb_cache:
            return _thumb_cache[key]
    data = None
    ext = os.path.splitext(full)[1].lower()
    if ext in VID_TYPES:
        if shutil.which("ffmpeg"):
            try:
                data = subprocess.run(
                    ["ffmpeg", "-loglevel", "error", "-ss", "0.5", "-i", full, "-frames:v", "1",
                     "-vf", "scale=300:-2", "-f", "image2", "-c:v", "mjpeg", "-"],
                    capture_output=True, timeout=30).stdout or None
            except Exception:
                data = None
    elif HEIF_OK:
        from PIL import ImageOps
        img = Image.open(full)
        img = ImageOps.exif_transpose(img)
        img.thumbnail((300, 300))
        if img.mode != "RGB":
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=75)
        data = buf.getvalue()
    with _thumb_lock:
        if len(_thumb_cache) > 3000:
            _thumb_cache.clear()
        _thumb_cache[key] = data
    return data


# ---------------------------------------------------------------- HTTPS (needed for "Save to Photos")

CERT_DIR = os.path.join(os.path.expanduser("~"), ".iphone_to_pc")
PRIVATE_NETS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
                "127.0.0.0/8"]


def ensure_certs(ips):
    """Create (once) a local CA and (every start) a server certificate for the current IPs.
    Returns (cert_file, key_file, ca_file) or None if 'cryptography' is missing."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except ImportError:
        return None

    os.makedirs(CERT_DIR, exist_ok=True)
    ca_key_f, ca_crt_f = os.path.join(CERT_DIR, "ca.key"), os.path.join(CERT_DIR, "ca.crt")
    srv_key_f, srv_crt_f = os.path.join(CERT_DIR, "server.key"), os.path.join(CERT_DIR, "server.crt")
    now = _dt.datetime.now(_dt.timezone.utc)

    def write_key(path, key):
        with open(path, "wb") as fh:
            fh.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    if os.path.exists(ca_key_f) and os.path.exists(ca_crt_f):
        with open(ca_key_f, "rb") as fh:
            ca_key = serialization.load_pem_private_key(fh.read(), None)
        with open(ca_crt_f, "rb") as fh:
            ca_crt = x509.load_pem_x509_certificate(fh.read())
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"iPhone to PC ({socket.gethostname()})"),
                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, "iPhone to PC (local)")])
        # Name constraints: this CA can only vouch for local/private addresses, never real websites.
        permitted = [x509.IPAddress(ipaddress.ip_network(n)) for n in PRIVATE_NETS] + \
                    [x509.DNSName("localhost"), x509.DNSName("local")]
        ca_crt = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                  .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
                  .not_valid_before(now - _dt.timedelta(days=1)).not_valid_after(now + _dt.timedelta(days=3650))
                  .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                  .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                               content_commitment=False, key_encipherment=False,
                                               data_encipherment=False, key_agreement=False,
                                               encipher_only=False, decipher_only=False), critical=True)
                  .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None),
                                 critical=True)
                  .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
                  .sign(ca_key, hashes.SHA256()))
        write_key(ca_key_f, ca_key)
        with open(ca_crt_f, "wb") as fh:
            fh.write(ca_crt.public_bytes(serialization.Encoding.PEM))

    sans = [x509.DNSName("localhost")]
    for ip in set(ips) | {"127.0.0.1"}:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if any(addr in ipaddress.ip_network(n) for n in PRIVATE_NETS):
            sans.append(x509.IPAddress(addr))
    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_crt = (x509.CertificateBuilder()
               .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "iPhone to PC server")]))
               .issuer_name(ca_crt.subject).public_key(srv_key.public_key())
               .serial_number(x509.random_serial_number())
               .not_valid_before(now - _dt.timedelta(days=1)).not_valid_after(now + _dt.timedelta(days=397))
               .add_extension(x509.SubjectAlternativeName(sans), critical=False)
               .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
               .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                              critical=False)
               .sign(ca_key, hashes.SHA256()))
    write_key(srv_key_f, srv_key)
    with open(srv_crt_f, "wb") as fh:
        fh.write(srv_crt.public_bytes(serialization.Encoding.PEM))
    return srv_crt_f, srv_key_f, ca_crt_f


def log(msg):
    print(f"[{_dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------- texts

LANG = "en"  # "bg" or "en"; can be overridden with --lang

TEXTS = {
    "bg": {
        "title": "iPhone → компютър",
        "pick": "Избери снимки / клипове",
        "tip": "💡 След „Add“ iPhone първо <b>подготвя</b> всички избрани файлове и чак тогава започва "
               "прехвърлянето. При стотици снимки и клипове това може да отнеме няколко минути.<br>"
               "✅ Вече прехвърлените файлове се <b>пропускат</b>. Ако някои не минат, просто избери пак "
               "същите (или всички) и ще се пратят само липсващите.<br>"
               "🔆 Не заключвай екрана и не излизай от Safari, докато тече прехвърлянето.",
        "shortcut_url": "Адрес за прекия път (Shortcut):",
        "preparing": "⏳ iPhone подготвя файловете… (може да отнеме минути)",
        "checking": "🔎 Проверка кои файлове вече са на компютъра…",
        "skipped": "пропуснати",
        "done": "Готово ✅ прехвърлени:",
        "skipped_have": "пропуснати (вече ги има)",
        "errors": "грешки",
        "not_prepared_summary": "⚠️ {n} файла iPhone не успя да подготви. Избери пак същите снимки (или всички) – "
                                "вече прехвърлените ще се пропуснат и ще се пратят само липсващите.",
        "errors_hint": "избери ги пак",
        "not_prepared": "iPhone не успя да подготви файла – избери го пак",
        "srv_running": " iPhone → компютър: сървърът работи",
        "srv_folder": " Папка:",
        "yes": "да",
        "no_heif": "НЕ (pip install pillow pillow-heif)",
        "no_ffmpeg": "НЕ (няма ffmpeg)",
        "srv_video": " HEVC видео → MP4:",
        "srv_shortcut": " Адрес за прекия път (Shortcut) на iPhone:",
        "srv_safari": " Или отвори в Safari на iPhone:",
        "srv_stop": " Спиране: Ctrl+C",
        "srv_stopped": "Спрян.",
        "tab_up": "📤 Към компютъра",
        "tab_down": "📥 Към iPhone",
        "down_tip": "Сложи снимки/клипове в папката на компютъра:<br><code>__OUTBOX__</code><br>"
                    "Тук ги маркирай → <b>Подготви</b> → <b>Запази в iPhone</b> → в менюто избери "
                    "<b>Save … Images</b> (Запази изображенията). Отиват направо в Photos.",
        "need_https": "🔒 За запазване направо в Photos страницата трябва да е отворена през защитена връзка. "
                      "Еднократна настройка (около 1 минута):<ol>"
                      "<li><a href=\"/ca.crt\">Изтегли сертификата</a> → <b>Allow</b> (Разреши) → <b>Close</b>.</li>"
                      "<li>Settings → <b>Profile Downloaded</b> (Изтеглен профил) → <b>Install</b> (Инсталирай). "
                      "Ако го няма горе: Settings → General → VPN &amp; Device Management.</li>"
                      "<li>Settings → General → About → <b>Certificate Trust Settings</b> → включи "
                      "<b>iPhone to PC</b>.</li>"
                      "<li>Отвори <a href=\"__HTTPS__\">__HTTPS__</a> и добави страницата в отметки.</li></ol>",
        "no_https": "🔒 Запазването в Photos изисква защитена връзка, а на компютъра липсва пакетът "
                    "<code>cryptography</code>. Изтрий папка <code>.venv</code> и пусни стартовия файл отново.",
        "refresh": "🔄 Обнови",
        "select_new": "Избери новите",
        "clear": "Изчисти",
        "prepare": "⬇️ Подготви ({n})",
        "save": "💾 Запази в iPhone ({n})",
        "loading": "Зареждане…",
        "empty": "Папката на компютъра е празна. Сложи снимки в нея и натисни „Обнови“.",
        "downloading": "⬇️ Подготовка {i} / {n}…",
        "ready": "✅ Готово. Натисни „Запази в iPhone“.",
        "batch_note": "(наведнъж до {n} от маркираните {m}; останалите след това)",
        "saved_ok": "✅ Запазени: {n}.",
        "more_left": "Остават маркирани: {n} – натисни „Подготви“ отново.",
        "cancelled": "Отказано.",
        "cant_share": "iPhone не може да запази тези файлове.",
        "srv_outbox": " Папка за телефона (PC → iPhone):",
        "srv_https": " Защитен адрес (за запазване в Photos):",
        "srv_no_https": " ! Няма защитен адрес (pip install cryptography)",
    },
    "en": {
        "title": "iPhone → computer",
        "pick": "Choose photos / videos",
        "tip": "💡 After you tap “Add”, the iPhone first <b>prepares</b> all selected files and only then "
               "starts the transfer. With hundreds of photos and videos this can take a few minutes.<br>"
               "✅ Files already transferred are <b>skipped</b>. If some fail, just select the same ones "
               "(or all) again and only the missing ones will be sent.<br>"
               "🔆 Don't lock the screen or leave Safari while the transfer is running.",
        "shortcut_url": "Address for the Shortcut:",
        "preparing": "⏳ The iPhone is preparing the files… (this can take minutes)",
        "checking": "🔎 Checking which files the computer already has…",
        "skipped": "skipped",
        "done": "Done ✅ transferred:",
        "skipped_have": "skipped (already there)",
        "errors": "errors",
        "not_prepared_summary": "⚠️ The iPhone could not prepare {n} files. Select the same photos (or all) again – "
                                "files already transferred are skipped and only the missing ones are sent.",
        "errors_hint": "select them again",
        "not_prepared": "the iPhone could not prepare this file – select it again",
        "srv_running": " iPhone → computer: server is running",
        "srv_folder": " Folder:",
        "yes": "yes",
        "no_heif": "NO (pip install pillow pillow-heif)",
        "no_ffmpeg": "NO (ffmpeg not found)",
        "srv_video": " HEVC video → MP4:",
        "srv_shortcut": " Address for the iPhone Shortcut:",
        "srv_safari": " Or open in Safari on the iPhone:",
        "srv_stop": " Stop: Ctrl+C",
        "srv_stopped": "Stopped.",
        "tab_up": "📤 To computer",
        "tab_down": "📥 To iPhone",
        "down_tip": "Put photos/videos in this folder on the computer:<br><code>__OUTBOX__</code><br>"
                    "Select them here → <b>Prepare</b> → <b>Save to iPhone</b> → in the menu choose "
                    "<b>Save … Images</b>. They go straight into Photos.",
        "need_https": "🔒 To save directly into Photos, this page has to be opened over a secure connection. "
                      "One-time setup (about 1 minute):<ol>"
                      "<li><a href=\"/ca.crt\">Download the certificate</a> → <b>Allow</b> → <b>Close</b>.</li>"
                      "<li>Settings → <b>Profile Downloaded</b> → <b>Install</b>. "
                      "If it isn't at the top: Settings → General → VPN &amp; Device Management.</li>"
                      "<li>Settings → General → About → <b>Certificate Trust Settings</b> → turn on "
                      "<b>iPhone to PC</b>.</li>"
                      "<li>Open <a href=\"__HTTPS__\">__HTTPS__</a> and bookmark it.</li></ol>",
        "no_https": "🔒 Saving to Photos needs a secure connection, but the <code>cryptography</code> package "
                    "is missing on the computer. Delete the <code>.venv</code> folder and run the start file again.",
        "refresh": "🔄 Refresh",
        "select_new": "Select new",
        "clear": "Clear",
        "prepare": "⬇️ Prepare ({n})",
        "save": "💾 Save to iPhone ({n})",
        "loading": "Loading…",
        "empty": "The folder on the computer is empty. Put photos in it and tap “Refresh”.",
        "downloading": "⬇️ Preparing {i} / {n}…",
        "ready": "✅ Ready. Tap “Save to iPhone”.",
        "batch_note": "(up to {n} of the {m} selected at a time; the rest afterwards)",
        "saved_ok": "✅ Saved: {n}.",
        "more_left": "Still selected: {n} – tap “Prepare” again.",
        "cancelled": "Cancelled.",
        "cant_share": "The iPhone can't save these files.",
        "srv_outbox": " Folder for the phone (PC → iPhone):",
        "srv_https": " Secure address (for saving to Photos):",
        "srv_no_https": " ! No secure address (pip install cryptography)",
    },
}


def T(key):
    return TEXTS[LANG][key]


# ---------------------------------------------------------------- web page

PAGE = """<!DOCTYPE html>
<html lang="{{lang}}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{title}}</title>
<style>
 body{font-family:-apple-system,system-ui,sans-serif;max-width:560px;margin:24px auto;padding:0 16px;color:#222}
 h1{font-size:22px} .box{background:#f3f4f6;border-radius:12px;padding:14px;margin:14px 0;font-size:14px}
 code{background:#e5e7eb;padding:2px 6px;border-radius:6px;word-break:break-all}
 label.btn{display:block;text-align:center;background:#0a84ff;color:#fff;border-radius:12px;padding:14px;font-size:17px;margin:10px 0}
 #st{font-size:17px;font-weight:600;margin:10px 0;white-space:pre-wrap} #log{white-space:pre-wrap;font-size:13px;color:#555;max-height:40vh;overflow:auto}
 progress{width:100%;height:14px}
 .tabs{display:flex;gap:6px;margin:10px 0} .tabs button{flex:1;padding:12px;border:0;border-radius:10px;font-size:16px;background:#e5e7eb;color:#222}
 .tabs button.on{background:#0a84ff;color:#fff}
 .row{display:flex;gap:6px;margin:8px 0} .row button{flex:1;padding:10px;border:0;border-radius:10px;background:#e5e7eb;font-size:15px;color:#222}
 button.big{display:block;width:100%;padding:14px;border:0;border-radius:12px;font-size:17px;margin:8px 0;background:#0a84ff;color:#fff}
 button.big.green{background:#34c759} button:disabled{opacity:.45}
 #grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(96px,1fr));gap:4px;margin:10px 0}
 .tile{position:relative;aspect-ratio:1;background:#e5e7eb;border-radius:6px;overflow:hidden}
 .tile img{width:100%;height:100%;object-fit:cover;display:block}
 .tile .ph{display:flex;align-items:center;justify-content:center;height:100%;font-size:32px}
 .tile .v{position:absolute;left:4px;bottom:3px;color:#fff;font-size:13px;text-shadow:0 0 3px #000}
 .tile.sel{outline:4px solid #0a84ff;outline-offset:-4px} .tile.sel::after{content:"✓";position:absolute;right:5px;top:4px;
   background:#0a84ff;color:#fff;border-radius:50%;width:22px;height:22px;text-align:center;line-height:22px;font-size:14px}
 .tile.done img,.tile.done .ph{opacity:.4} .tile.done::before{content:"💾";position:absolute;left:5px;top:3px;font-size:14px;z-index:1}
 #dst{font-size:16px;font-weight:600;margin:8px 0;white-space:pre-wrap} ol{padding-left:20px} li{margin:6px 0}
</style></head><body>
<h1>📲 {{title}}</h1>
<div class="tabs"><button id="tab-up">{{tab_up}}</button><button id="tab-down">{{tab_down}}</button></div>
<div id="sec-up">
<label class="btn">{{pick}}
 <input id="f" type="file" multiple hidden
  accept="image/*,video/*,image/heic,image/heif,video/quicktime,.heic,.heif,.mov"></label>
<div id="st"></div>
<progress id="p" value="0" max="1" hidden></progress>
<div id="log"></div>
<div class="box">{{tip}}<br><br>{{shortcut_url}} <code>__URL__</code></div>
</div>
<div id="sec-down" hidden>
<div class="box" id="httpsbox" hidden></div>
<div class="row"><button id="refresh">{{refresh}}</button><button id="selnew">{{select_new}}</button><button id="clear">{{clear}}</button></div>
<div id="dst"></div>
<progress id="dp" value="0" max="1" hidden></progress>
<button class="big" id="prep" disabled></button>
<button class="big green" id="save" hidden></button>
<div id="grid"></div>
<div class="box">{{down_tip}}</div>
</div>
<script>
const L = __TEXTS__;
const token = new URLSearchParams(location.search).get('token') || '';
const inp = document.getElementById('f'), st = document.getElementById('st'),
      p = document.getElementById('p'), log = document.getElementById('log');
const say = t => st.textContent = t, add = t => { log.textContent = t + '\\n' + log.textContent; };
const MB = b => (b / 1048576).toFixed(1);
let busy = false;

inp.addEventListener('click', () => { if (!busy) say(L.preparing); });
inp.addEventListener('cancel', () => { if (!busy) say(''); });

inp.addEventListener('change', async () => {
  const files = [...inp.files];
  if (!files.length) { say(''); return; }
  busy = true; log.textContent = '';
  let lock = null;
  try { lock = await navigator.wakeLock?.request('screen'); } catch (e) {}

  // Skip files the computer already has.
  say(L.checking);
  let have = new Set();
  try {
    const r = await fetch('/check', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Token': token},
      body: JSON.stringify(files.map(f => ({name: f.name, size: f.size})))});
    if (r.ok) have = new Set((await r.json()).have);
  } catch (e) {}
  const todo = files.filter((f, i) => !have.has(i));
  const totalBytes = todo.reduce((s, f) => s + f.size, 0);
  let done = 0, ok = 0, fail = 0, notPrepared = 0, sentBytes = 0, next = 0;
  p.hidden = false; p.max = Math.max(todo.length, 1); p.value = 0;
  const show = () => say(`⬆️ ${done} / ${todo.length}  (${MB(sentBytes)} / ${MB(totalBytes)} MB)` +
                         (have.size ? `, ${L.skipped}: ${have.size}` : ''));
  show();

  async function worker() {
    while (next < todo.length) {
      const file = todo[next++];
      for (let attempt = 1; ; attempt++) {
        try {
          const r = await fetch('/upload', {method: 'POST', body: file,
            headers: {'X-Filename': encodeURIComponent(file.name), 'X-Token': token}});
          const j = await r.json();
          if (j.not_prepared) { notPrepared++; add('⚠️ ' + file.name + ': ' + L.not_prepared); break; }
          if (!r.ok) throw new Error(j.error || r.status);
          ok++; add('✅ ' + j.saved); break;
        } catch (err) {
          if (attempt < 3) { await new Promise(r => setTimeout(r, 2000)); continue; }
          fail++; add('❌ ' + file.name + ': ' + err.message); break;
        }
      }
      done++; sentBytes += file.size; p.value = done; show();
    }
  }
  await Promise.all([worker(), worker(), worker()]);
  say(`${L.done} ${ok}` + (have.size ? `, ${L.skipped_have}: ${have.size}` : '') +
      (fail ? `, ${L.errors}: ${fail} (${L.errors_hint})` : '') +
      (notPrepared ? '\\n\\n' + L.not_prepared_summary.replace('{n}', notPrepared) : ''));
  try { await lock?.release(); } catch (e) {}
  busy = false; inp.value = '';
});

// ------------------------------------------------ PC -> iPhone
const $ = id => document.getElementById(id);
const tq = token ? '?token=' + encodeURIComponent(token) : '';
const encPath = p => p.split('/').map(encodeURIComponent).join('/');
const grid = $('grid'), dst = $('dst'), dp = $('dp'), btnPrep = $('prep'), btnSave = $('save');
const MAX_FILES = 25, MAX_BYTES = 300 * 1048576;
let items = [], sel = new Set(), prepared = null, busy2 = false, loaded = false;
const saved = new Set(JSON.parse(localStorage.saved || '[]'));
const keyOf = it => it.p + '|' + it.s + '|' + it.m;
const canSave = window.isSecureContext && !!navigator.canShare;

// Certificate already trusted? Then move to the secure address on its own.
if (!window.isSecureContext && L.https_url) {
  const ctl = new AbortController(); setTimeout(() => ctl.abort(), 3000);
  fetch(L.https_url + 'ping', {mode: 'no-cors', cache: 'no-store', signal: ctl.signal})
    .then(() => location.replace(L.https_url + location.search + location.hash))
    .catch(() => {});
}

if (!canSave) {
  const box = $('httpsbox'); box.hidden = false;
  box.innerHTML = L.https_url ? L.need_https.replaceAll('__HTTPS__', L.https_url + (token ? '?token=' + encodeURIComponent(token) : '')) : L.no_https;
}

function update() {
  btnPrep.textContent = L.prepare.replace('{n}', sel.size);
  btnPrep.disabled = !sel.size || busy2 || !canSave;
  btnSave.hidden = !prepared;
  if (prepared) btnSave.textContent = L.save.replace('{n}', prepared.files.length);
}

function render() {
  grid.innerHTML = '';
  items.forEach((it, i) => {
    const d = document.createElement('div'); d.className = 'tile';
    const img = document.createElement('img'); img.loading = 'lazy'; img.alt = it.n;
    img.src = '/thumb/' + encPath(it.p) + tq;
    img.onerror = () => { const ph = document.createElement('div'); ph.className = 'ph';
                          ph.textContent = it.k === 'video' ? '🎬' : '🖼️'; img.replaceWith(ph); };
    d.append(img);
    if (it.k === 'video') { const v = document.createElement('span'); v.className = 'v'; v.textContent = '▶'; d.append(v); }
    if (saved.has(keyOf(it))) d.classList.add('done');
    if (sel.has(i)) d.classList.add('sel');
    d.onclick = () => { if (busy2) return; sel.has(i) ? sel.delete(i) : sel.add(i);
                        d.classList.toggle('sel', sel.has(i)); prepared = null; update(); };
    grid.append(d);
  });
}

async function loadList() {
  if (busy2) return;
  dst.textContent = L.loading;
  try {
    const r = await fetch('/api/files' + tq); if (!r.ok) throw new Error(r.status);
    items = (await r.json()).files;
  } catch (e) { dst.textContent = '❌ ' + e.message; return; }
  sel.clear(); prepared = null; loaded = true; render(); update();
  dst.textContent = items.length ? '' : L.empty;
}

$('refresh').onclick = loadList;
$('selnew').onclick = () => { sel = new Set(items.map((_, i) => i).filter(i => !saved.has(keyOf(items[i]))));
                              prepared = null; render(); update(); };
$('clear').onclick = () => { sel.clear(); prepared = null; render(); update(); };

btnPrep.onclick = async () => {
  busy2 = true; prepared = null; update();
  const batch = []; let bytes = 0;
  for (const i of [...sel].sort((a, b) => a - b)) {
    if (batch.length && (batch.length >= MAX_FILES || bytes + items[i].s > MAX_BYTES)) break;
    batch.push(i); bytes += items[i].s;
  }
  const files = []; let got = 0; dp.hidden = false; dp.max = bytes || 1; dp.value = 0;
  try {
    for (const [n, i] of batch.entries()) {
      const it = items[i];
      dst.textContent = L.downloading.replace('{i}', n + 1).replace('{n}', batch.length);
      const r = await fetch('/file/' + encPath(it.p) + tq);
      if (!r.ok) throw new Error(it.n + ': ' + r.status);
      files.push(new File([await r.blob()], it.n, {type: it.t}));
      got += it.s; dp.value = got;
    }
    if (!navigator.canShare({files})) throw new Error(L.cant_share);
    prepared = {files, idx: batch};
    dst.textContent = L.ready + (sel.size > batch.length ? '\\n' + L.batch_note.replace('{n}', batch.length).replace('{m}', sel.size) : '');
  } catch (e) { dst.textContent = '❌ ' + e.message; }
  dp.hidden = true; busy2 = false; update();
};

btnSave.onclick = () => {
  if (!prepared) return;
  const pr = prepared;
  navigator.share({files: pr.files}).then(() => {
    for (const i of pr.idx) { saved.add(keyOf(items[i])); sel.delete(i);
      grid.children[i].classList.remove('sel'); grid.children[i].classList.add('done'); }
    localStorage.saved = JSON.stringify([...saved]);
    prepared = null; update();
    dst.textContent = L.saved_ok.replace('{n}', pr.files.length) + (sel.size ? '\\n' + L.more_left.replace('{n}', sel.size) : '');
  }).catch(e => { dst.textContent = e.name === 'AbortError' ? L.cancelled : '❌ ' + e.message; });
};

// ------------------------------------------------ tabs
function showTab(t) {
  for (const k of ['up', 'down']) { $('sec-' + k).hidden = k !== t; $('tab-' + k).classList.toggle('on', k === t); }
  localStorage.tab = t;
  if (t === 'down' && !loaded) loadList();
}
$('tab-up').onclick = () => showTab('up');
$('tab-down').onclick = () => showTab('down');
showTab(localStorage.tab === 'down' ? 'down' : 'up');
update();
</script></body></html>"""


def render_page(url, https_url=""):
    page = PAGE
    for key in ("title", "pick", "tip", "shortcut_url", "tab_up", "tab_down", "refresh", "select_new",
                "clear", "down_tip"):
        page = page.replace("{{" + key + "}}", T(key))
    page = page.replace("__OUTBOX__", html.escape(CONFIG["outbox"]))
    js_keys = ("preparing", "checking", "skipped", "done", "skipped_have", "errors",
               "errors_hint", "not_prepared", "not_prepared_summary", "need_https", "no_https",
               "prepare", "save", "loading", "empty", "downloading", "ready", "batch_note",
               "saved_ok", "more_left", "cancelled", "cant_share")
    js = {k: T(k) for k in js_keys}
    js["https_url"] = https_url
    texts = json.dumps(js, ensure_ascii=False).replace("</", "<\\/")
    return (page.replace("{{lang}}", LANG).replace("__TEXTS__", texts)
                .replace("__URL__", html.escape(url)))


# ---------------------------------------------------------------- server

class Handler(BaseHTTPRequestHandler):
    server_version = "PhotoReceiver/1.0"

    def log_message(self, *a):  # silence default access log
        pass

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        tok = CONFIG["token"]
        if not tok:
            return True
        q = parse_qs(urlparse(self.path).query)
        return self.headers.get("X-Token") == tok or q.get("token", [""])[0] == tok

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/ping":
            return self._json(200, {"ok": True})
        if path in ("/", "/index.html"):
            hostname = (self.headers.get("Host") or lan_ips()[0]).rsplit(":", 1)[0]
            https_url = f"https://{hostname}:{CONFIG['https_port']}/" if CONFIG.get("https_ok") else ""
            body = render_page(f"http://{hostname}:{CONFIG['port']}/upload", https_url).encode()
            return self._send(200, "text/html; charset=utf-8", body)
        if path == "/ca.crt":
            if not CONFIG.get("ca_file"):
                return self._json(404, {"error": "no certificate"})
            with open(CONFIG["ca_file"], "rb") as fh:
                return self._send(200, "application/x-x509-ca-cert", fh.read(),
                                  {"Content-Disposition": 'attachment; filename="iPhone-to-PC.crt"'})
        if not self._authorized():
            return self._json(403, {"error": "wrong token"})
        if path == "/api/files":
            return self._json(200, {"files": outbox_list()})
        if path.startswith("/thumb/"):
            full = outbox_path(path[len("/thumb/"):])
            data = make_thumb(full) if full else None
            if not data:
                return self._json(404, {"error": "no thumbnail"})
            return self._send(200, "image/jpeg", data, {"Cache-Control": "max-age=86400"})
        if path.startswith("/file/"):
            full = outbox_path(path[len("/file/"):])
            if not full:
                return self._json(404, {"error": "not found"})
            ext = os.path.splitext(full)[1].lower()
            self.send_response(200)
            self.send_header("Content-Type", IMG_TYPES.get(ext) or VID_TYPES.get(ext) or "application/octet-stream")
            self.send_header("Content-Length", str(os.path.getsize(full)))
            self.end_headers()
            with open(full, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile, CHUNK)
            return
        self._json(404, {"error": "not found"})

    def _send(self, code, ctype, body, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self, out):
        total = 0
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            while True:
                line = self.rfile.readline().strip()
                size = int(line.split(b";")[0], 16)
                if size == 0:
                    while self.rfile.readline().strip():
                        pass
                    break
                left = size
                while left:
                    data = self.rfile.read(min(CHUNK, left))
                    if not data:
                        raise IOError("connection closed")
                    out.write(data)
                    left -= len(data)
                total += size
                self.rfile.readline()
        else:
            left = int(self.headers.get("Content-Length") or 0)
            while left:
                data = self.rfile.read(min(CHUNK, left))
                if not data:
                    raise IOError("connection closed")
                out.write(data)
                left -= len(data)
                total += len(data)
        return total

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/upload", "/check"):
            return self._json(404, {"error": "not found"})
        if not self._authorized():
            return self._json(403, {"error": "wrong token"})
        if path == "/check":
            try:
                items = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"[]")
                have = [i for i, it in enumerate(items) if manifest_has(it.get("name"), it.get("size", -1))]
                return self._json(200, {"have": have})
            except Exception as e:
                return self._json(400, {"error": str(e)})
        name = self.headers.get("X-Filename") or parse_qs(urlparse(self.path).query).get("name", [""])[0]
        tmp = os.path.join(CONFIG["dest"], f".incoming_{uuid.uuid4().hex}")
        try:
            with open(tmp, "wb") as f:
                size = self._read_body(f)
            if size == 0:
                os.remove(tmp)
                return self._json(400, {"error": "empty body"})
            if size < 4096:
                with open(tmp, "rb") as f:
                    head = f.read(16)
                if head.startswith(b"bplist00"):
                    # iOS sends an empty archived object instead of the photo when its
                    # picker failed to prepare the file (seen with large selections).
                    os.remove(tmp)
                    log(f"✘ {unquote(name)}: {T('not_prepared')}")
                    return self._json(422, {"error": T("not_prepared"), "not_prepared": True})
            final = process(tmp, name)
            manifest_add(name, size, os.path.basename(final))
            log(f"✔ {os.path.basename(final)}  ({size / 1048576:.1f} MB) from {self.client_address[0]}")
            self._json(200, {"ok": True, "saved": os.path.basename(final)})
        except Exception as e:
            if os.path.exists(tmp):
                os.remove(tmp)
            log(f"✘ upload failed: {e}")
            try:
                self._json(500, {"error": str(e)})
            except Exception:
                pass


def main():
    global LANG
    default_dest = os.path.join(os.path.expanduser("~"), "Pictures", "iPhone")
    ap = argparse.ArgumentParser(description="Receive photos/videos from an iPhone over Wi-Fi.")
    ap.add_argument("--dest", default=default_dest, help=f"folder to save to (default: {default_dest})")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--quality", type=int, default=92, help="JPEG quality 1-100 (default 92)")
    ap.add_argument("--keep-heic", action="store_true", help="also keep the original HEIC file")
    ap.add_argument("--convert-video", action="store_true", help="convert HEVC videos to H.264 MP4 (needs ffmpeg)")
    ap.add_argument("--token", default="", help="optional password; the iPhone must send header X-Token")
    default_outbox = os.path.join(os.path.expanduser("~"), "Pictures", "ToPhone")
    ap.add_argument("--outbox", default=default_outbox,
                    help=f"folder with photos to send to the iPhone (default: {default_outbox})")
    ap.add_argument("--https-port", type=int, default=8766, help="port of the secure address (default 8766)")
    ap.add_argument("--lang", choices=sorted(TEXTS), default=LANG, help=f"interface language (default: {LANG})")
    a = ap.parse_args()
    LANG = a.lang

    os.makedirs(a.dest, exist_ok=True)
    os.makedirs(a.outbox, exist_ok=True)
    CONFIG.update(dest=os.path.abspath(a.dest), port=a.port, quality=a.quality,
                  keep_heic=a.keep_heic, convert_video=a.convert_video, token=a.token,
                  outbox=os.path.abspath(a.outbox), https_port=a.https_port)

    ips = lan_ips()
    certs = ensure_certs(ips)
    if certs:
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certs[0], certs[1])
            ssrv = ThreadingHTTPServer(("0.0.0.0", a.https_port), Handler)
            ssrv.socket = ctx.wrap_socket(ssrv.socket, server_side=True)
            threading.Thread(target=ssrv.serve_forever, daemon=True).start()
            CONFIG.update(https_ok=True, ca_file=certs[2])
        except Exception as e:
            print(f" ! HTTPS: {e}")

    srv = ThreadingHTTPServer(("0.0.0.0", a.port), Handler)
    print("=" * 62)
    print(T("srv_running"))
    print(f"{T('srv_folder')}  {CONFIG['dest']}")
    print(f" HEIC → JPEG: {T('yes') if HEIF_OK else T('no_heif')}")
    if a.convert_video:
        print(f"{T('srv_video')} {T('yes') if shutil.which('ffmpeg') else T('no_ffmpeg')}")
    print(T("srv_shortcut"))
    for ip in ips:
        print(f"     http://{ip}:{a.port}/upload")
    print(T("srv_safari"))
    for ip in ips:
        print(f"     http://{ip}:{a.port}/" + (f"?token={a.token}" if a.token else ""))
    print(f"{T('srv_outbox')}  {CONFIG['outbox']}")
    if CONFIG.get("https_ok"):
        print(T("srv_https"))
        for ip in ips:
            print(f"     https://{ip}:{a.https_port}/" + (f"?token={a.token}" if a.token else ""))
    else:
        print(T("srv_no_https"))
    print(T("srv_stop"))
    print("=" * 62, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n" + T("srv_stopped"))


if __name__ == "__main__":
    main()
