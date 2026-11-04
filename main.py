import asyncio
import html
import json
import logging
import os
import shutil
import tempfile
import threading
import time

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from aiogram import Bot, Dispatcher, Router, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)


# ============================================================
# CONFIGURATION
# ============================================================

SCRIPT_DIR = Path(__file__).resolve().parent

# Telegram Bot API (cloud) refuses uploads above 50 MB. Stay a bit below.
MAX_UPLOAD_BYTES = 49 * 1000 * 1000

# Refuse very long media (seconds). Set to 0 to disable.
MAX_DURATION_SECONDS = 3 * 60 * 60

# MP4 quality ladder: tries the highest first, steps down if the file
# would not fit into Telegram's upload limit.
MP4_HEIGHTS = (720, 480, 360, 240)

# How many downloads may run at the same time (all users together).
MAX_CONCURRENT_JOBS = 2

# Seconds between progress message edits (Telegram rate limits edits).
PROGRESS_INTERVAL = 2.0


def load_config() -> dict:
    """Look for secrets.json next to main.py, then one folder above."""
    for candidate in (SCRIPT_DIR / "secrets.json", SCRIPT_DIR.parent / "secrets.json"):
        if candidate.exists():
            with candidate.open("r", encoding="utf-8") as file:
                return json.load(file)
    return {}


CONFIG = load_config()

# The BOT_TOKEN environment variable wins over secrets.json.
BOT_TOKEN = os.environ.get("BOT_TOKEN") or CONFIG.get("bot_token")

if not isinstance(BOT_TOKEN, str) or not BOT_TOKEN.strip():
    raise RuntimeError(
        "No bot token found. Put it in secrets.json as "
        '{"bot_token": "..."} next to main.py, or set BOT_TOKEN.'
    )

BOT_TOKEN = BOT_TOKEN.strip()

# Optional: path to a Netscape-format cookies.txt. Helps when YouTube says
# "Sign in to confirm you're not a bot". Set "cookies_file" in secrets.json.
COOKIES_FILE = CONFIG.get("cookies_file")


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

logger = logging.getLogger("MTRDownloader")


# ============================================================
# PLATFORMS
# ============================================================

PLATFORMS = {
    "youtube": {
        "label": "YouTube",
        "icon": "▶️",
        "domains": {"youtube.com", "youtu.be", "youtube-nocookie.com"},
    },
    "twitter": {
        "label": "X",
        "icon": "𝕏",
        "domains": {"x.com", "twitter.com"},
    },
    "tiktok": {
        "label": "TikTok",
        "icon": "🎵",
        "domains": {"tiktok.com"},
    },
}


def host_matches(host: str, domains: set[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def is_valid_url(value: str, platform: str) -> bool:
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False

    if parsed.scheme not in {"http", "https"}:
        return False

    config = PLATFORMS.get(platform)
    if not config or not parsed.hostname:
        return False

    return host_matches(parsed.hostname, config["domains"])


# ============================================================
# ROUTER / STATE
# ============================================================

router = Router()
job_slots = asyncio.Semaphore(MAX_CONCURRENT_JOBS)


class DownloadStates(StatesGroup):
    waiting_link = State()
    waiting_format = State()


class CancelledByUser(Exception):
    pass


class TooLarge(Exception):
    pass


@dataclass
class Job:
    cancel_event: threading.Event = field(default_factory=threading.Event)
    percent: int = 0
    stage: str = "Starting"


# chat_id -> Job (one running job per chat)
jobs: dict[int, Job] = {}


# ============================================================
# KEYBOARDS
# ============================================================

def platform_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"{cfg['icon']} {cfg['label']}",
                callback_data=f"platform:{key}",
            )
        ]
        for key, cfg in PLATFORMS.items()
    ]
    rows.append(
        [InlineKeyboardButton(text="💼 LinkedIn", callback_data="platform:linkedin")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def format_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎬 MP4", callback_data="format:mp4"),
                InlineKeyboardButton(text="🎵 MP3", callback_data="format:mp3"),
            ],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="cancel")],
        ]
    )


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Cancel", callback_data="cancel")]
        ]
    )


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Platforms", callback_data="menu")]
        ]
    )


# ============================================================
# PROGRESS DISPLAY
# ============================================================

def progress_bar(percent: int, length: int = 18) -> str:
    filled = int(length * percent / 100)
    return "▓" * filled + "░" * (length - filled)


def format_progress(job: Job, elapsed: float) -> str:
    return (
        f"⚙️ <b>{html.escape(job.stage)}</b>\n\n"
        f"<code>{progress_bar(job.percent)}</code> <b>{job.percent}%</b>\n\n"
        f"⏱ {elapsed:.0f}s"
    )


# ============================================================
# YT-DLP HELPERS (blocking code, always run in a thread)
# ============================================================

def base_ydl_options() -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "restrictfilenames": True,
        "noprogress": True,
    }

    if COOKIES_FILE and Path(COOKIES_FILE).exists():
        options["cookiefile"] = COOKIES_FILE

    return options


def fetch_info_sync(url: str) -> dict:
    with yt_dlp.YoutubeDL(base_ydl_options()) as ydl:
        info = ydl.extract_info(url, download=False)

    if not info:
        raise RuntimeError("No information returned.")

    # A playlist/channel URL that slipped through: take the first entry.
    if info.get("entries"):
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise RuntimeError("Nothing to download at this link.")
        info = entries[0]

    return info


def mp4_format_selector(height: int) -> str:
    # Prefer H.264 + AAC (plays inline in Telegram), then fall back.
    return (
        f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]"
        f"/b[height<={height}][ext=mp4]"
        f"/bv*[height<={height}]+ba"
        f"/b[height<={height}]"
        f"/b"
    )


def download_sync(
    url: str,
    output_format: str,
    height: int | None,
    out_dir: Path,
    job: Job,
) -> Path:
    def check_cancel():
        if job.cancel_event.is_set():
            raise CancelledByUser()

    def progress_hook(data: dict):
        check_cancel()

        downloaded = data.get("downloaded_bytes") or 0
        total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0

        # A single stream already above the limit: no point continuing.
        if downloaded > MAX_UPLOAD_BYTES or total > MAX_UPLOAD_BYTES:
            raise TooLarge()

        if data.get("status") == "downloading":
            job.stage = "Downloading"
            if total:
                # Never go backwards (video stream, then audio stream).
                job.percent = max(job.percent, min(95, int(downloaded / total * 95)))
        elif data.get("status") == "finished":
            job.percent = max(job.percent, 95)

    def postprocessor_hook(data: dict):
        check_cancel()
        if data.get("status") == "started":
            job.stage = "Converting"
            job.percent = max(job.percent, 96)

    options = base_ydl_options()
    options.update(
        {
            "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
        }
    )

    if output_format == "mp3":
        options.update(
            {
                "format": "bestaudio/best",
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ],
            }
        )
    else:
        options.update(
            {
                "format": mp4_format_selector(height or 720),
                "merge_output_format": "mp4",
            }
        )

    wanted_ext = ".mp3" if output_format == "mp3" else ".mp4"

    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.extract_info(url, download=True)

    check_cancel()

    files = sorted(
        (p for p in out_dir.iterdir() if p.suffix.lower() == wanted_ext),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    if not files:
        raise RuntimeError("Download finished but no output file was created.")

    result = files[0]

    if result.stat().st_size > MAX_UPLOAD_BYTES:
        result.unlink(missing_ok=True)
        raise TooLarge()

    return result


def download_with_ladder_sync(
    url: str,
    output_format: str,
    out_dir: Path,
    job: Job,
) -> Path:
    if output_format == "mp3":
        return download_sync(url, "mp3", None, out_dir, job)

    for height in MP4_HEIGHTS:
        job.percent = 0
        job.stage = f"Downloading {height}p"

        # Clean leftovers from the previous attempt.
        for leftover in out_dir.iterdir():
            leftover.unlink(missing_ok=True)

        try:
            return download_sync(url, "mp4", height, out_dir, job)
        except TooLarge:
            logger.info("%dp too large for Telegram, trying lower quality", height)
            continue
        except yt_dlp.utils.DownloadError as error:
            if "larger than max-filesize" in str(error):
                continue
            raise

    raise TooLarge()


def friendly_error(error: Exception) -> str:
    text = str(error)
    lowered = text.lower()

    if isinstance(error, TooLarge):
        return (
            "File is larger than Telegram's 50 MB bot upload limit, "
            "even at the lowest quality. Try MP3 or a shorter video."
        )
    if "sign in to confirm" in lowered or "not a bot" in lowered:
        return (
            "YouTube asked for sign-in (bot check). Add a cookies.txt and set "
            '"cookies_file" in secrets.json.'
        )
    if "private" in lowered:
        return "This video is private."
    if "age" in lowered and "restricted" in lowered:
        return "This video is age-restricted. A cookies file is needed."
    if "unavailable" in lowered or "not available" in lowered:
        return "Video unavailable (removed, blocked in your region, or the downloader needs an update)."
    if "ffmpeg" in lowered or "ffprobe" in lowered:
        return "FFmpeg is missing. Install it and make sure it is on PATH."
    if "unsupported url" in lowered:
        return "Unsupported link."
    return "Download failed. See the bot console for details."


# ============================================================
# /start AND MENU
# ============================================================

@router.message(CommandStart())
async def start_handler(message: Message, state: FSMContext):
    await state.clear()

    await message.answer(
        "👋 <b>MTR Downloader</b>\n\nSelect platform:",
        reply_markup=platform_keyboard(),
    )


@router.callback_query(F.data == "menu")
async def menu_handler(callback: CallbackQuery, state: FSMContext):
    await state.clear()

    await callback.message.edit_text(
        "🌐 <b>Select platform</b>",
        reply_markup=platform_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("platform:"))
async def platform_handler(callback: CallbackQuery, state: FSMContext):
    platform = callback.data.split(":", 1)[1]
    config = PLATFORMS.get(platform)

    if not config:
        await callback.answer("Coming soon 🚧", show_alert=True)
        return

    await state.clear()
    await state.set_state(DownloadStates.waiting_link)
    await state.update_data(platform=platform)

    await callback.message.edit_text(
        f"{config['icon']} <b>{config['label']}</b>\n\nSend the video link.",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


# ============================================================
# LINK
# ============================================================

@router.message(DownloadStates.waiting_link, F.text)
async def link_handler(message: Message, state: FSMContext):
    data = await state.get_data()
    platform = data.get("platform", "youtube")
    url = message.text.strip()

    if not is_valid_url(url, platform):
        await message.answer(
            f"❌ That is not a valid {PLATFORMS[platform]['label']} link."
        )
        return

    status = await message.answer("⏳ Looking up the video...")

    try:
        info = await asyncio.to_thread(fetch_info_sync, url)
    except Exception as error:
        logger.warning("Metadata lookup failed: %s", error)
        await status.edit_text(
            f"⚠️ {html.escape(friendly_error(error))}",
            reply_markup=back_keyboard(),
        )
        return

    if info.get("is_live"):
        await status.edit_text(
            "⚠️ Live streams are not supported.",
            reply_markup=back_keyboard(),
        )
        return

    duration = info.get("duration") or 0
    if MAX_DURATION_SECONDS and duration > MAX_DURATION_SECONDS:
        await status.edit_text(
            "⚠️ This video is too long for this bot.",
            reply_markup=back_keyboard(),
        )
        return

    title = info.get("title") or "Untitled"
    author = info.get("uploader") or info.get("channel") or "Unknown"

    await state.update_data(url=url, title=title, author=author, duration=duration)
    await state.set_state(DownloadStates.waiting_format)

    minutes, seconds = divmod(int(duration), 60)
    length = f"⏱ {minutes}:{seconds:02d}\n" if duration else ""

    await status.edit_text(
        f"<b>{html.escape(title)}</b>\n"
        f"👤 {html.escape(author)}\n"
        f"{length}\n"
        "Choose format:",
        reply_markup=format_keyboard(),
    )


# ============================================================
# FORMAT -> DOWNLOAD -> UPLOAD
# ============================================================

@router.callback_query(DownloadStates.waiting_format, F.data.startswith("format:"))
async def format_handler(callback: CallbackQuery, state: FSMContext, bot: Bot):
    output_format = callback.data.split(":", 1)[1]

    if output_format not in {"mp3", "mp4"}:
        await callback.answer("Invalid format.")
        return

    chat_id = callback.message.chat.id

    if chat_id in jobs:
        await callback.answer("A download is already running.", show_alert=True)
        return

    data = await state.get_data()
    url = data.get("url")
    title = data.get("title") or "Untitled"
    author = data.get("author") or ""
    duration = int(data.get("duration") or 0)

    if not url:
        await callback.answer("Session expired. Use /start.", show_alert=True)
        await state.clear()
        return

    await state.clear()
    await callback.answer()

    job = Job()
    jobs[chat_id] = job
    status = callback.message

    await status.edit_text("⏳ Waiting for a free slot...", reply_markup=cancel_keyboard())

    temp_dir = Path(tempfile.mkdtemp(prefix="mtr_"))

    try:
        async with job_slots:
            if job.cancel_event.is_set():
                raise CancelledByUser()

            job.stage = "Starting"
            worker = asyncio.create_task(
                asyncio.to_thread(
                    download_with_ladder_sync, url, output_format, temp_dir, job
                )
            )

            started_at = time.monotonic()
            last_text = ""

            while not worker.done():
                await asyncio.sleep(PROGRESS_INTERVAL)

                text = format_progress(job, time.monotonic() - started_at)
                if worker.done() or job.cancel_event.is_set() or text == last_text:
                    continue

                try:
                    await status.edit_text(text, reply_markup=cancel_keyboard())
                    last_text = text
                except Exception:
                    pass  # rate limit or "message not modified"

            result_path: Path = await worker

        await status.edit_text("📤 <b>Uploading...</b>")

        caption = f"✅ <b>{html.escape(title)}</b>"
        upload = FSInputFile(result_path, filename=f"{result_path.stem}{result_path.suffix}")

        if output_format == "mp4":
            await bot.send_video(
                chat_id,
                upload,
                caption=caption,
                duration=duration or None,
                supports_streaming=True,
                request_timeout=600,
            )
        else:
            await bot.send_audio(
                chat_id,
                upload,
                title=title[:64],
                performer=author[:64] or None,
                duration=duration or None,
                caption=caption,
                request_timeout=600,
            )

        await status.delete()

    except CancelledByUser:
        logger.info("Job cancelled by user in chat %s", chat_id)

    except yt_dlp.utils.DownloadError as error:
        # yt-dlp wraps exceptions raised inside hooks.
        if job.cancel_event.is_set():
            logger.info("Job cancelled by user in chat %s", chat_id)
        else:
            logger.error("Download failed: %s", error)
            await safe_edit(status, f"❌ {html.escape(friendly_error(error))}")

    except Exception as error:
        if job.cancel_event.is_set():
            logger.info("Job cancelled by user in chat %s", chat_id)
        else:
            logger.exception("Processing failed")
            await safe_edit(status, f"❌ {html.escape(friendly_error(error))}")

    finally:
        jobs.pop(chat_id, None)
        shutil.rmtree(temp_dir, ignore_errors=True)


async def safe_edit(message: Message, text: str):
    try:
        await message.edit_text(text, reply_markup=back_keyboard())
    except Exception:
        try:
            await message.answer(text, reply_markup=back_keyboard())
        except Exception:
            pass


# ============================================================
# CANCEL
# ============================================================

@router.callback_query(F.data == "cancel")
async def cancel_handler(callback: CallbackQuery, state: FSMContext):
    chat_id = callback.message.chat.id

    job = jobs.get(chat_id)
    if job:
        job.cancel_event.set()

    await state.clear()

    await callback.message.edit_text(
        "❌ <b>Cancelled</b>",
        reply_markup=back_keyboard(),
    )
    await callback.answer("Cancelled.")


# ============================================================
# FALLBACK
# ============================================================

@router.message(F.text)
async def fallback_handler(message: Message):
    await message.answer("Use /start to open MTR Downloader.")


# ============================================================
# MAIN
# ============================================================

def check_dependencies():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise SystemExit(
            "ffmpeg / ffprobe not found on PATH.\n"
            "Windows: winget install Gyan.FFmpeg   (then reopen the terminal)"
        )

    if not (shutil.which("deno") or shutil.which("node")):
        logger.warning(
            "No JavaScript runtime (deno/node) found. YouTube downloads may "
            "fail or be limited. Windows: winget install DenoLand.Deno"
        )


async def main():
    check_dependencies()

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(router)

    me = await bot.get_me()
    logger.info("MTR Downloader started as @%s", me.username)

    try:
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()
        logger.info("MTR Downloader stopped.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped.")
