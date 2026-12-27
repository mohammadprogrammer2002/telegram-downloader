#!/usr/bin/env python3
"""Owner-only Telegram downloader bot running next to a local Bot API server.

The local server (telegram-bot-api --local, same container) lifts the upload
limit from 50 MB to 2 GB and accepts file:// paths, so downloaded files are
sent straight from disk. Secrets come from environment variables only:
BOT_TOKEN, TELEGRAM_API_ID, TELEGRAM_API_HASH (the last two are used by the
entrypoint to start the local server). OWNER_ID restricts the bot to one
Telegram account.
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:8081")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
DOWNLOAD_DIR = os.path.join(DATA_DIR, "downloads")
MAX_BYTES = 1900 * 1024 * 1024
URL_RE = re.compile(r"https?://[^\s]+")
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
AUDIO_EXT = {".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
QUALITIES = [360, 480, 720, 1080, 2160]
pending = {}  # token -> url, for quality buttons
pending_lock = threading.Lock()


def api(method, payload=None, timeout=60):
    url = f"{API_BASE}/bot{BOT_TOKEN}/{method}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            return {"ok": False, "description": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "description": str(exc)}


def send_text(chat_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "text": "\u200f" + text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return api("sendMessage", payload)


def edit_text(chat_id, message_id, text):
    return api("editMessageText", {
        "chat_id": chat_id, "message_id": message_id, "text": "\u200f" + text})


def run(cmd, timeout=1800):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


SKIP_EXT = {".part", ".ytdl", ".aria2", ".tmp", ".temp", ".json"}


def collect(out_dir):
    """Every downloaded file counts: video, photo, audio or any document."""
    files = []
    for root, _dirs, names in os.walk(out_dir):
        for name in sorted(names):
            path = os.path.join(root, name)
            ext = os.path.splitext(name)[1].lower()
            if ext in SKIP_EXT or os.path.getsize(path) == 0:
                continue
            kind = ("video" if ext in VIDEO_EXT else
                    "audio" if ext in AUDIO_EXT else
                    "photo" if ext in PHOTO_EXT else "document")
            files.append({"path": path, "type": kind, "size": os.path.getsize(path)})
    return files


def spotify_search_query(url):
    """Spotify audio itself is DRM-locked; find the same track via search."""
    try:
        oembed = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(url, safe="")
        request = urllib.request.Request(oembed, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            title = json.loads(response.read().decode("utf-8")).get("title", "")
        return f"ytsearch1:{title}" if title else None
    except Exception:
        return None


def download(url, out_dir, height=None, audio=False, playlist=False):
    """Download from anywhere: social/video/music sites (yt-dlp covers
    ~1800 extractors incl. Aparat), photo sites (gallery-dl), Google Drive,
    Spotify (matched track), magnet/torrent and direct files (aria2)."""
    os.makedirs(out_dir, exist_ok=True)
    errors = []

    def attempt(name, cmd, timeout=1800):
        try:
            _code, output = run(cmd, timeout=timeout)
            files = collect(out_dir)
            if files:
                return files
            tail = output.strip().splitlines()[-1][:200] if output.strip() else "no file"
            errors.append(f"{name}: {tail}")
        except Exception as exc:
            errors.append(f"{name}: {exc}")
        return None

    if url.startswith("magnet:"):
        files = attempt("aria2", ["aria2c", "--seed-time=0", "--summary-interval=0",
                                  "-d", out_dir, url], timeout=3600)
        return (files, None) if files else ([], " | ".join(errors))

    if "open.spotify.com" in url:
        query = spotify_search_query(url)
        if query:
            url, audio = query, True

    template = os.path.join(out_dir, "%(title).80s [%(id)s].%(ext)s")
    cmd = ["yt-dlp", "--no-warnings", "--restrict-filenames",
           "--max-filesize", "12G", "-o", template]
    cmd += ["--playlist-end", "10"] if playlist else ["--no-playlist"]
    if audio:
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "192K"]
    else:
        cap = height or 2160
        cmd += ["-f",
                f"bv*[ext=mp4][height<={cap}]+ba[ext=m4a]/b[ext=mp4][height<={cap}]"
                f"/bv*[height<={cap}]+ba/b[height<={cap}]/bv*+ba/b",
                "--merge-output-format", "mp4"]
    cmd.append(url)
    files = attempt("yt-dlp", cmd)
    if files:
        return files, None

    if not audio and not url.startswith("ytsearch"):
        files = attempt("gallery-dl",
                        ["gallery-dl", "--range", "1-20", "-d", out_dir, url],
                        timeout=600)
        if files:
            return files, None

    if "drive.google.com" in url:
        files = attempt("gdown", ["gdown", "--fuzzy", "-O", out_dir + "/", url],
                        timeout=1800)
        if files:
            return files, None

    if url.startswith("http"):
        # Direct file of any kind (video, mp3, pdf, zip, apk, torrent file…)
        files = attempt("aria2", ["aria2c", "-x", "8", "-s", "8",
                                  "--summary-interval=0", "-d", out_dir, url],
                        timeout=3600)
        if files:
            return files, None

    return [], " | ".join(errors)


def send_file(chat_id, item, caption=None):
    method, field = {
        "video": ("sendVideo", "video"),
        "photo": ("sendPhoto", "photo"),
        "audio": ("sendAudio", "audio"),
    }.get(item["type"], ("sendDocument", "document"))
    payload = {"chat_id": chat_id, field: "file://" + os.path.abspath(item["path"])}
    if item["type"] == "video":
        payload["supports_streaming"] = True
    if caption:
        payload["caption"] = caption[:1024]
    return api(method, payload, timeout=1800)


def probe_duration(path):
    code, output = run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration", "-of", "csv=p=0", path], timeout=60)
    try:
        return float(output.strip()) if code == 0 else 0.0
    except ValueError:
        return 0.0


def split_video(path):
    """Split a >2 GB video into playable parts under the Telegram limit."""
    import math
    size, duration = os.path.getsize(path), probe_duration(path)
    if duration <= 0:
        return []
    parts = max(2, math.ceil(size / (1800 * 1024 * 1024)))
    base, _ext = os.path.splitext(path)
    for attempt in range(4):
        segment_time = duration / parts
        pattern = f"{base}-part%02d.mp4"
        if attempt < 3:
            cmd = ["ffmpeg", "-y", "-i", path, "-c", "copy",
                   "-f", "segment", "-segment_time", f"{segment_time:.2f}",
                   "-reset_timestamps", "1", pattern]
        else:
            cmd = ["ffmpeg", "-y", "-i", path,
                   "-c:v", "libx264", "-crf", "21", "-preset", "fast",
                   "-force_key_frames", f"expr:gte(t,n_forced*{segment_time:.2f})",
                   "-c:a", "aac", "-b:a", "128k",
                   "-f", "segment", "-segment_time", f"{segment_time:.2f}",
                   "-reset_timestamps", "1", pattern]
        code, _ = run(cmd, timeout=3600)
        folder = os.path.dirname(path) or "."
        made = sorted(os.path.join(folder, name) for name in os.listdir(folder)
                      if name.startswith(os.path.basename(base) + "-part")
                      and name.endswith(".mp4"))
        if code == 0 and made and all(0 < os.path.getsize(p) <= MAX_BYTES for p in made):
            os.remove(path)
            return [{"path": p, "type": "video", "size": os.path.getsize(p)}
                    for p in made]
        for p in made:
            os.remove(p)
        parts = int(parts * 1.5) + 1
    return []


def split_file(path):
    made = []
    with open(path, "rb") as handle:
        index = 1
        while True:
            chunk = handle.read(1800 * 1024 * 1024)
            if not chunk:
                break
            part = f"{path}.part{index:02d}"
            with open(part, "wb") as out:
                out.write(chunk)
            made.append({"path": part, "type": "document",
                         "size": os.path.getsize(part)})
            index += 1
    if made:
        os.remove(path)
    return made


def fit_for_telegram(item):
    if item["size"] <= MAX_BYTES:
        return [item]
    if item["type"] == "video":
        parts = split_video(item["path"])
        if parts:
            return parts
    return split_file(item["path"])


def do_download(chat_id, url, height=None, audio=False, playlist=False):
    label = "MP3" if audio else (f"{height}p" if height and height < 2160 else
                                 "4K" if height == 2160 else "بهترین کیفیت")
    status = send_text(chat_id, f"⬇️ دارم دانلود می‌کنم ({label})…")
    status_id = (status.get("result") or {}).get("message_id")
    out_dir = os.path.join(DOWNLOAD_DIR, uuid.uuid4().hex)
    try:
        files, error = download(url, out_dir, height=height, audio=audio,
                                playlist=playlist)
        if not files:
            text = ("❌ دانلود نشد. اگر پست خصوصی است یا ورود به حساب می‌خواهد، "
                    "نمی‌توانم دانلودش کنم.\n" + (error or ""))
            if status_id:
                edit_text(chat_id, status_id, text)
            else:
                send_text(chat_id, text)
            return
        sendable = []
        for item in files[:10]:
            sendable.extend(fit_for_telegram(item))
        if len(sendable) > len(files):
            send_text(chat_id, f"📦 فایل بزرگ‌تر از ۲ گیگابایت بود؛ به {len(sendable)} بخش تقسیمش کردم و به ترتیب می‌فرستم.")
        sent = 0
        for item in sendable[:30]:
            result = send_file(chat_id, item)
            if result.get("ok"):
                sent += 1
            else:
                send_text(chat_id, "❌ ارسال فایل نشد: " + str(result.get("description", ""))[:200])
        if status_id:
            edit_text(chat_id, status_id,
                      f"✅ تمام شد ({label})." if sent else "❌ چیزی ارسال نشد.")
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def quality_keyboard(url):
    token = uuid.uuid4().hex[:12]
    with pending_lock:
        pending[token] = url
        while len(pending) > 50:
            pending.pop(next(iter(pending)))
    row1 = [{"text": f"{q}p", "callback_data": f"q:{q}:{token}"} for q in QUALITIES[:3]]
    row2 = [{"text": "1080p", "callback_data": f"q:1080:{token}"},
            {"text": "4K", "callback_data": f"q:2160:{token}"},
            {"text": "🎵 MP3", "callback_data": f"q:mp3:{token}"}]
    return {"inline_keyboard": [row1, row2]}


HELP = ("⬇️ دانلودر همه‌چیزم؛ لینک هر چیزی را بفرست تا فایلش را بدهم:\n"
        "اینستاگرام، یوتیوب، توییتر، تیک‌تاک، فیسبوک، آپارات، پینترست، ردیت، "
        "توییچ، ویمیو، ساندکلاد، اسپاتیفای، بندکمپ و هزاران سایت دیگر.\n"
        "عکس و آلبوم، ویدیو با کیفیت 360 تا 4K، موزیک MP3، پلی‌لیست، "
        "فایل مستقیم (pdf و zip و apk و…)، گوگل‌درایو و حتی لینک مگنت و تورنت.\n"
        "اسم آهنگ را هم بنویسی پیداش می‌کنم؛ مثلاً: آهنگ …\n"
        "بعد از فرستادن لینک کیفیت را با دکمه‌ها انتخاب کن، یا عددش را کنار "
        "لینک بنویس. برای صدا بنویس mp3.")


def handle_message(message):
    sender = (message.get("from") or {}).get("id")
    chat_id = (message.get("chat") or {}).get("id")
    if sender != OWNER_ID or chat_id != OWNER_ID:
        return  # owner only, silently ignore everyone else
    text = (message.get("text") or "").strip()
    if text in ("/start", "/help"):
        send_text(chat_id, HELP)
        return
    magnet = re.search(r"magnet:\?[^\s]+", text)
    if magnet:
        threading.Thread(target=do_download, args=(chat_id, magnet.group(0)),
                         daemon=True).start()
        return
    urls = URL_RE.findall(text)
    if not urls:
        # Music by name: "آهنگ <name>" or "/song <name>"
        song = re.match(r"(?:آهنگ|موزیک|/song)\s+(.+)", text)
        if song:
            threading.Thread(
                target=do_download,
                args=(chat_id, f"ytsearch1:{song.group(1)}"),
                kwargs={"audio": True}, daemon=True).start()
        else:
            send_text(chat_id, HELP)
        return
    url = urls[0].rstrip(").,،")
    lowered = text.lower()
    if "پلی‌لیست" in text or "پلی لیست" in text or "playlist" in lowered:
        threading.Thread(target=do_download, args=(chat_id, url),
                         kwargs={"playlist": True}, daemon=True).start()
        return
    if "mp3" in lowered or "موزیک" in text or "آهنگ" in text:
        threading.Thread(target=do_download, args=(chat_id, url),
                         kwargs={"audio": True}, daemon=True).start()
        return
    match = re.search(r"\b(360|480|720|1080|2160)\b", text)
    if match or "4k" in lowered:
        height = 2160 if "4k" in lowered else int(match.group(1))
        threading.Thread(target=do_download, args=(chat_id, url),
                         kwargs={"height": height}, daemon=True).start()
        return
    send_text(chat_id, "🎬 کیفیت را انتخاب کن:", reply_markup=quality_keyboard(url))


def handle_callback(callback):
    sender = (callback.get("from") or {}).get("id")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    if sender != OWNER_ID or chat_id != OWNER_ID:
        return
    api("answerCallbackQuery", {"callback_query_id": callback.get("id")})
    parts = (callback.get("data") or "").split(":")
    if len(parts) != 3 or parts[0] != "q":
        return
    with pending_lock:
        url = pending.pop(parts[2], None)
    if not url:
        send_text(chat_id, "این لینک قدیمی شده؛ دوباره بفرستش.")
        return
    if parts[1] == "mp3":
        threading.Thread(target=do_download, args=(chat_id, url),
                         kwargs={"audio": True}, daemon=True).start()
    else:
        threading.Thread(target=do_download, args=(chat_id, url),
                         kwargs={"height": int(parts[1])}, daemon=True).start()


def cleanup_old_files():
    """Keep the small disk from filling: downloads are deleted right after
    sending; this janitor only removes leftovers from crashes and the local
    Bot API server's media cache."""
    now = time.time()
    try:
        for name in os.listdir(DOWNLOAD_DIR):
            path = os.path.join(DOWNLOAD_DIR, name)
            if now - os.path.getmtime(path) > 6 * 3600:
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass
    media_dirs = {"videos", "documents", "photos", "audio", "voice",
                  "video_notes", "animations", "stickers"}
    tgapi_dir = os.path.join(DATA_DIR, "tgapi")
    for root, dirs, files in os.walk(tgapi_dir):
        if os.path.basename(root) not in media_dirs:
            continue
        for name in files:
            path = os.path.join(root, name)
            try:
                if now - os.path.getmtime(path) > 3600:
                    os.remove(path)
            except OSError:
                pass


def janitor():
    while True:
        cleanup_old_files()
        time.sleep(600)


def main():
    # Nothing can be mid-download at startup, so clear any leftovers.
    shutil.rmtree(DOWNLOAD_DIR, ignore_errors=True)
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    threading.Thread(target=janitor, daemon=True).start()
    offset_file = os.path.join(DATA_DIR, "offset.txt")
    offset = 0
    if os.path.isfile(offset_file):
        try:
            offset = int(open(offset_file).read().strip() or 0)
        except ValueError:
            offset = 0
    # Wait for the local Bot API server, then announce readiness in logs.
    for _ in range(60):
        me = api("getMe", timeout=10)
        if me.get("ok"):
            print("Downloader bot ready:", me["result"].get("username"), flush=True)
            break
        time.sleep(2)
    else:
        print("Local Bot API server did not answer getMe; check api_id/api_hash "
              "and that the bot was logged out of the cloud API once.", flush=True)
    api("setMyCommands", {"commands": [
        {"command": "start", "description": "شروع و راهنما"},
        {"command": "help", "description": "راهنمای دانلودر"},
    ]})
    while True:
        result = api("getUpdates", {
            "offset": offset, "timeout": 30,
            "allowed_updates": ["message", "callback_query"],
        }, timeout=45)
        if not result.get("ok"):
            print("getUpdates failed:", result.get("description"), flush=True)
            time.sleep(5)
            continue
        for update in result.get("result", []):
            offset = max(offset, update.get("update_id", 0) + 1)
            try:
                if "message" in update:
                    handle_message(update["message"])
                elif "callback_query" in update:
                    handle_callback(update["callback_query"])
            except Exception as exc:
                print("update handling failed:", exc, flush=True)
        with open(offset_file, "w") as handle:
            handle.write(str(offset))


if __name__ == "__main__":
    main()
