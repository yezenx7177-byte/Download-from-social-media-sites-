import os
import re
import time
import asyncio
import logging
import subprocess
from aiohttp import web
import yt_dlp
from pyrogram import Client, filters
from pyrogram.types import Message

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

API_ID = int(os.environ.get("API_ID", 0))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
PORT = int(os.environ.get("PORT", 8080))

DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

app = Client(
    "super_downloader_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workers=8
)

async def health_check(request):
    return web.Response(text="Bot is running smoothly!")

async def start_web_server():
    web_app = web.Application()
    web_app.router.add_get("/", health_check)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"Web server started on port {PORT}")

def download_media(url: str, unique_id: str) -> dict:
    raw_template = os.path.join(DOWNLOAD_DIR, f"{unique_id}_raw.%(ext)s")
    final_mp4 = os.path.join(DOWNLOAD_DIR, f"{unique_id}_final.mp4")

    ydl_opts = {
        'format': 'bestvideo+bestaudio/best',
        'outtmpl': raw_template,
        'merge_output_format': 'mp4',
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
        'concurrent_fragment_downloads': 4,
        'geo_bypass': True,
        'http_headers': {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
        }
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        downloaded_file = ydl.prepare_filename(info)

    # البحث عن الملف المحمّل الفعلي مهما كان امتداده
    base_raw, _ = os.path.splitext(downloaded_file)
    for ext in ['.mp4', '.mkv', '.webm', '.mov']:
        if os.path.exists(base_raw + ext):
            downloaded_file = base_raw + ext
            break

    # تحويل إجباري عبر ffmpeg لضمان صوت AAC وصورة H.264 متوافقة 100% مع تليجرام
    cmd = [
        "ffmpeg", "-y",
        "-i", downloaded_file,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "23",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-ac", "2",
        "-movflags", "+faststart",
        final_mp4
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

    # حذف الملف الخام المؤقت فوراً
    if os.path.exists(downloaded_file):
        try:
            os.remove(downloaded_file)
        except Exception:
            pass

    return {
        'file_path': final_mp4,
        'title': info.get('title', 'فيديو محمّل'),
        'duration': int(info.get('duration') or 0),
        'width': int(info.get('width') or 0),
        'height': int(info.get('height') or 0),
    }

@app.on_message(filters.command("start") & filters.private)
async def start_cmd(client: Client, message: Message):
    await message.reply_text(
        "👋 **أهلاً بك في بوت التحميل السريع!**\n\n"
        "أرسل لي أي رابط من:\n"
        "• **تيك توك (TikTok)** بدون علامة مائية\n"
        "• **إنستغرام (Instagram)** ريلز ومنشورات\n"
        "• **يوتيوب شورتس (YouTube)**\n"
        "• **إكس / تويتر (X)**\n\n"
        "وسأقوم بتحميله وإرساله لك بأعلى جودة وصوت واضح فوراً! 🚀"
    )

@app.on_message(filters.text & filters.private)
async def handle_url(client: Client, message: Message):
    url_match = re.search(r'(https?://[^\s]+)', message.text)
    if not url_match:
        await message.reply_text("⚠️ الرجاء إرسال رابط صالح يبدأ بـ `http` أو `https`.")
        return

    url = url_match.group(1)
    status_msg = await message.reply_text("⏳ **جاري التحميل ومعالجة الصوت والصورة...**")
    unique_id = f"{message.from_user.id}_{int(time.time())}"
    file_path = None

    try:
        loop = asyncio.get_running_loop()
        media_info = await loop.run_in_executor(None, download_media, url, unique_id)
        file_path = media_info['file_path']

        if not os.path.exists(file_path):
            raise Exception("لم يتم العثور على الملف بعد المعالجة.")

        await status_msg.edit_text("📤 **جاري الرفع إلى تليجرام...**")

        video_kwargs = {
            "chat_id": message.chat.id,
            "video": file_path,
            "caption": f"🎬 **{media_info['title'][:100]}**\n\n✅ تم التحميل بواسطة البوت",
            "supports_streaming": True,
        }
        if media_info['duration'] > 0:
            video_kwargs["duration"] = media_info['duration']
        if media_info['width'] > 0 and media_info['height'] > 0:
            video_kwargs["width"] = media_info['width']
            video_kwargs["height"] = media_info['height']

        await client.send_video(**video_kwargs)
        await status_msg.delete()

    except Exception as e:
        error_text = str(e)
        logger.error(f"Error downloading {url}: {error_text}")
        await status_msg.edit_text(
            f"❌ **تعذر تحميل هذا الرابط.**\n"
            f"السبب المحتمل: الحساب خاص، أو الرابط محمي.\n"
            f"`{error_text[:150]}`"
        )
    finally:
        if file_path and os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass

async def main():
    await start_web_server()
    await app.start()
    logger.info("Bot is now LIVE and ready!")
    await asyncio.Event().wait()

if __name__ == "__main__":
    app.run(main())
