"""بوت التحميل الشامل — يحمّل من جميع منصات التواصل الاجتماعي
فيديو • صوت • صور • ريلزات • حالات • كاروسيل • قوائم تشغيل
السرعة: تحليل فوري + تحميل متوازي + كاش للنتائج المتكررة + تحديث تقدم مباشر
"""

import asyncio
import base64
import os
import re
import shutil
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import yt_dlp
from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

# ================== الإعدادات ==================
API_ID = int(os.environ.get("API_ID", "0") or 0)
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
DEV_ID = 6913101408
COOKIE_FILE = os.environ.get("COOKIES_FILE", "") or None

if not (API_ID and API_HASH and BOT_TOKEN):
    raise SystemExit("ناقص متغيرات: API_ID, API_HASH, BOT_TOKEN")

bot = Client("downloader_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN, workers=16)

URL_RE = re.compile(r"https?://[^\s<>\"']+")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".ts", ".m4v")
AUDIO_EXT = (".mp3", ".m4a", ".opus", ".ogg", ".wav", ".flac", ".aac")
MAX_UPLOAD = 1900 * 1024 * 1024  # حد تيليجرام للبوتات (~2GB)

POOL = ThreadPoolExecutor(max_workers=8)
SEM = asyncio.Semaphore(5)
CACHE = {}      # url -> (ts, info)
URLS = {}       # short_id -> url
TMP_ROOT = tempfile.mkdtemp(prefix="dlbot_")

PLATFORMS = {
    "youtube.com": "يوتيوب", "youtu.be": "يوتيوب",
    "tiktok.com": "تيك توك", "instagram.com": "إنستجرام",
    "twitter.com": "تويتر X", "x.com": "تويتر X",
    "facebook.com": "فيسبوك", "fb.watch": "فيسبوك",
    "snapchat.com": "سناب شات", "pinterest.": "بينترست",
    "reddit.com": "ريديت", "soundcloud.com": "ساوند كلاود",
    "vimeo.com": "فيميو", "twitch.tv": "تويتش",
    "dailymotion.com": "ديلي موشن", "linkedin.com": "لينكدإن",
    "threads.net": "ثريدز", "likee.video": "لايكي",
    "kwai.com": "كواي", "t.me": "تيليجرام",
}


def platform_of(url: str) -> str:
    low = url.lower()
    for k, v in PLATFORMS.items():
        if k in low:
            return v
    return "رابط مباشر"


def fmt_dur(sec):
    try:
        sec = int(sec or 0)
    except Exception:
        return ""
    if sec <= 0:
        return ""
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(b):
    try:
        b = float(b or 0)
    except Exception:
        return ""
    if b <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"


def bar(pct: float) -> str:
    pct = max(0.0, min(100.0, pct))
    filled = int(pct / 10)
    return "█" * filled + "░" * (10 - filled)


# ================== yt-dlp ==================
def base_opts(out_dir: str = None, audio: bool = False):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "no_color": True,
        "noplaylist": False,
        "socket_timeout": 15,
        "retries": 2,
        "fragment_retries": 2,
        "concurrent_fragment_downloads": 4,
        "nocheckcertificate": True,
        "geo_bypass": True,
        "ignoreerrors": False,
        "extractor_retries": 1,
    }
    if COOKIE_FILE and os.path.exists(COOKIE_FILE):
        opts["cookiefile"] = COOKIE_FILE
    if out_dir:
        opts["outtmpl"] = os.path.join(out_dir, "%(id).40s.%(ext)s")
        opts["restrictfilenames"] = True
    return opts


def analyze(url: str):
    """تحليل الرابط: عنوان، مدة، صورة، هل قائمة/كاروسيل"""
    now = time.time()
    hit = CACHE.get(url)
    if hit and now - hit[0] < 300:
        return hit[1]
    opts = base_opts()
    opts["extract_flat"] = "in_playlist"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    entries = info.get("entries")
    data = {
        "title": info.get("title") or "بدون عنوان",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "thumb": info.get("thumbnail"),
        "duration": info.get("duration") or 0,
        "is_playlist": bool(entries and len(list(entries)) > 1) if entries else False,
        "count": 1,
        "url": url,
    }
    if entries:
        lst = [e for e in entries if e]
        data["count"] = len(lst)
        if len(lst) == 1:
            e = lst[0]
            data["title"] = e.get("title") or data["title"]
            data["duration"] = e.get("duration") or data["duration"]
            data["thumb"] = e.get("thumbnail") or data["thumb"]
    CACHE[url] = (now, data)
    return data


def _hook_factory(prog: dict):
    def hook(d):
        try:
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                prog["pct"] = (done / total * 100) if total else 0
                prog["speed"] = d.get("speed") or 0
                prog["eta"] = d.get("eta") or 0
                prog["done"] = done
                prog["total"] = total
            elif d.get("status") == "finished":
                prog["pct"] = 100
        except Exception:
            pass
    return hook


def download(url: str, quality: str, prog: dict):
    """تنزيل الفيديو/الصوت بالجودة المطلوبة. يرجع مسار الملف"""
    out_dir = tempfile.mkdtemp(dir=TMP_ROOT)
    audio = quality == "audio"
    opts = base_opts(out_dir, audio)
    if audio:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    elif quality == "720":
        opts["format"] = "bv*[height<=720]+ba/b[height<=720]/b"
        opts["merge_output_format"] = "mp4"
    elif quality == "480":
        opts["format"] = "bv*[height<=480]+ba/b[height<=480]/b"
        opts["merge_output_format"] = "mp4"
    else:  # best
        opts["format"] = "bv*[height<=1080]+ba/b[height<=1080]/b"
        opts["merge_output_format"] = "mp4"
    opts["progress_hooks"] = [_hook_factory(prog)]
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = ydl.prepare_filename(info)
    if audio:
        cand = os.path.splitext(path)[0] + ".mp3"
        if os.path.exists(cand):
            path = cand
    # في بعض الحالات الدمج يغيّر الامتداد
    if not os.path.exists(path):
        base = os.path.splitext(path)[0]
        for f in os.listdir(out_dir):
            if f.startswith(os.path.basename(base)):
                path = os.path.join(out_dir, f)
                break
    return path, out_dir, info


def download_direct(url: str, prog: dict):
    """تنزيل مباشر لأي رابط صورة/ملف"""
    out_dir = tempfile.mkdtemp(dir=TMP_ROOT)
    name = url.split("?")[0].rstrip("/").split("/")[-1] or "file"
    if "." not in name:
        name += ".jpg"
    name = re.sub(r"[^\w\.\-]", "_", name)[-60:]
    path = os.path.join(out_dir, name)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r, open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            prog["done"], prog["total"] = done, total
            prog["pct"] = (done / total * 100) if total else 0
    return path, out_dir


def extract_playlist(url: str):
    """يرجع عناصر القائمة (للكاروسيل/ألبومات الصور)"""
    opts = base_opts()
    opts["extract_flat"] = "in_playlist"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    items = []
    for e in info.get("entries") or []:
        if not e:
            continue
        items.append({
            "url": e.get("url") or e.get("webpage_url"),
            "title": e.get("title") or "",
        })
    return items


# ================== واجهة المستخدم ==================
def card_text(info: dict, platform: str):
    lines = [
        f"<b>{info['title'][:120]}</b>",
        "",
        f"🌐 المنصة: <b>{platform}</b>",
    ]
    if info.get("uploader"):
        lines.append(f"👤 <b>{info['uploader'][:60]}</b>")
    if info.get("duration"):
        lines.append(f"⏱ المدة: <b>{fmt_dur(info['duration'])}</b>")
    if info.get("is_playlist"):
        lines.append(f"📦 قائمة فيها <b>{info['count']}</b> عنصر")
    lines.append("")
    lines.append("⚡ اختر الصيغة:")
    return "\n".join(lines)


def card_markup(uid: str):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎬 أفضل جودة", callback_data=f"dl|best|{uid}"),
         InlineKeyboardButton("📱 720p", callback_data=f"dl|720|{uid}")],
        [InlineKeyboardButton("🎵 صوت MP3", callback_data=f"dl|audio|{uid}"),
         InlineKeyboardButton("📱 480p", callback_data=f"dl|480|{uid}")],
    ])


HELP = (
    "🚀 <b>بوت التحميل الشامل</b>\n\n"
    "أرسل أي رابط من أي تطبيق وأنا أحملّه لك فوراً:\n"
    "• يوتيوب • تيك توك • إنستجرام • تويتر X\n"
    "• فيسبوك • سناب شات • بينترست • ريديت\n"
    "• ساوند كلاود • فيميو • تويتش وأكثر\n\n"
    "🎬 فيديو • 🎵 صوت MP3 • 🖼 صور • 📲 ريلزات • 📦 قوائم\n\n"
    "فقط الصق الرابط وأرسله 👇"
)


@bot.on_message(filters.command("start") & filters.private)
async def start_cmd(client: Client, m: Message):
    await m.reply(HELP)


# ================== استقبال الروابط ==================
@bot.on_message(filters.text & filters.regex(r"https?://") & ~filters.regex(r"^/"))
async def on_link(client: Client, m: Message):
    urls = URL_RE.findall(m.text or "")
    if not urls:
        return
    url = urls[0].rstrip(".,;)")
    platform = platform_of(url)

    # رابط صورة مباشرة
    if url.lower().split("?")[0].endswith(IMG_EXT):
        await send_direct(client, m, url, platform)
        return

    status = await m.reply("🔍 جاري تحليل الرابط...")
    try:
        info = await asyncio.to_thread(analyze, url)
    except Exception as e:
        await status.edit(f"❌ ما قدرت أقرأ الرابط\n<code>{str(e)[:150]}</code>")
        return

    uid = base64.urlsafe_b64encode(url.encode()).decode()[:16]
    URLS[uid] = url

    text = card_text(info, platform)
    if info.get("thumb"):
        try:
            await status.delete()
            await m.reply_photo(info["thumb"], caption=text, reply_markup=card_markup(uid))
            return
        except Exception:
            pass
    await status.edit(text, reply_markup=card_markup(uid))


async def send_direct(client, m, url, platform):
    status = await m.reply("🖼 جاري تحميل الصورة...")
    prog = {}
    try:
        path, out_dir = await asyncio.to_thread(download_direct, url, prog)
        await client.send_photo(m.chat.id, path)
        await status.delete()
        shutil.rmtree(out_dir, ignore_errors=True)
    except Exception as e:
        await status.edit(f"❌ فشل تحميل الصورة\n<code>{str(e)[:120]}</code>")


# ================== الأزرار ==================
@bot.on_callback_query(filters.regex(r"^dl\|"))
async def on_quality(client: Client, cq: CallbackQuery):
    try:
        _, quality, uid = cq.data.split("|")
    except Exception:
        await cq.answer("زر غير صالح", show_alert=True)
        return
    url = URLS.get(uid)
    if not url:
        await cq.answer("الرابط انتهت صلاحيته، أرسله من جديد", show_alert=True)
        return

    await cq.answer("✅ بدأت التحميل")
    labels = {"best": "أفضل جودة", "720": "720p", "480": "480p", "audio": "صوت MP3"}
    prog_msg = await cq.message.reply(
        f"⏳ <b>جاري تحميل: {labels.get(quality, quality)}</b>\n\n{bar(0)} 0%"
    )

    if SEM.locked():
        await prog_msg.edit(f"⏳ <b>قيد الانتظار...</b>\n{bar(0)} 0%")

    async with SEM:
        prog = {"pct": 0, "speed": 0, "eta": 0, "done": 0, "total": 0}
        task = asyncio.create_task(asyncio.to_thread(download, url, quality, prog))

        # حلقة تحديث التقدم
        while not task.done():
            pct = prog.get("pct", 0)
            speed = fmt_size(prog.get("speed", 0)) + "/s" if prog.get("speed") else ""
            eta = fmt_dur(prog.get("eta", 0))
            done, total = fmt_size(prog.get("done", 0)), fmt_size(prog.get("total", 0))
            try:
                await prog_msg.edit(
                    f"⏳ <b>جاري تحميل: {labels.get(quality, quality)}</b>\n\n"
                    f"{bar(pct)} <b>{pct:.0f}%</b>\n"
                    f"📥 {done} / {total}\n"
                    f"⚡ {speed}" + (f" • ⏱ {eta}" if eta else "")
                )
            except Exception:
                pass
            await asyncio.sleep(2)

        try:
            path, out_dir, info = await task
        except Exception as e:
            await prog_msg.edit(f"❌ فشل التحميل\n<code>{str(e)[:150]}</code>")
            return

        size = os.path.getsize(path)
        if size > MAX_UPLOAD:
            shutil.rmtree(out_dir, ignore_errors=True)
            await prog_msg.edit("❌ الملف أكبر من حد تيليجرام (2GB). اختر جودة أقل 📱")
            return

        await prog_msg.edit(f"📤 <b>جاري الإرسال...</b>\n{bar(100)} 100%\n📦 {fmt_size(size)}")

        title = (info.get("title") or "ملف")[:120]
        ext = os.path.splitext(path)[1].lower()

        # قائمة/كاروسيل: نرسل كل الملفات
        files = sorted(
            [os.path.join(out_dir, f) for f in os.listdir(out_dir)],
            key=lambda p: os.path.getmtime(p)
        )
        if len(files) > 1:
            sent = 0
            for fpath in files[:10]:
                fext = os.path.splitext(fpath)[1].lower()
                try:
                    if fext in IMG_EXT:
                        await client.send_photo(cq.message.chat.id, fpath)
                    elif fext in VIDEO_EXT:
                        await client.send_video(cq.message.chat.id, fpath, supports_streaming=True)
                    else:
                        await client.send_document(cq.message.chat.id, fpath)
                    sent += 1
                except Exception:
                    continue
            shutil.rmtree(out_dir, ignore_errors=True)
            await prog_msg.edit(f"✅ <b>تم إرسال {sent} عنصر</b> من القائمة")
            return

        try:
            if quality == "audio" or ext in AUDIO_EXT:
                await client.send_audio(cq.message.chat.id, path, title=title)
            elif ext in VIDEO_EXT:
                dur = int(info.get("duration") or 0)
                await client.send_video(cq.message.chat.id, path, caption=f"🎬 <b>{title}</b>",
                                         duration=dur, supports_streaming=True)
            else:
                await client.send_document(cq.message.chat.id, path, caption=f"📦 <b>{title}</b>")
            await prog_msg.delete()
        except Exception as e:
            await prog_msg.edit(f"❌ فشل الإرسال\n<code>{str(e)[:150]}</code>")
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)


print("🚀 بوت التحميل الشامل يشتغل...")
bot.run()
