import asyncio
import html
import json
import logging
import os
import shutil
import socket
import tempfile
import threading
import time

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from aiogram import Bot, Dispatcher, Router, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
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
    InputProfilePhotoStatic,
    Message,
)


# ============================================================
# CONFIGURATION
# ============================================================

SCRIPT_DIR = Path(__file__).resolve().parent
APP_NAME = "INWIT"
DEVELOPER_NAME = "Tanvir"
MAIN_LOGO = SCRIPT_DIR / "main_logo.png"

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

logger = logging.getLogger(APP_NAME)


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
    "instagram": {
        "label": "Instagram",
        "icon": "📸",
        "domains": {"instagram.com", "instagr.am"},
    },
    "facebook": {
        "label": "Facebook",
        "icon": "📘",
        "domains": {"facebook.com", "fb.watch", "fb.com"},
    },
    "reddit": {
        "label": "Reddit",
        "icon": "👽",
        "domains": {"reddit.com", "redd.it"},
    },
    "linkedin": {
        "label": "LinkedIn",
        "icon": "💼",
        "domains": {"linkedin.com", "lnkd.in"},
    },
    "other": {
        "label": "Other yt-dlp sites",
        "icon": "🌐",
        "domains": set(),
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


def detect_platform(value: str) -> str | None:
    """Return the known platform for a URL, or `other` for HTTP(S) URLs."""
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None

    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None

    for platform, config in PLATFORMS.items():
        if platform != "other" and host_matches(parsed.hostname, config["domains"]):
            return platform

    return "other"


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
    downloaded: int = 0
    total: int = 0
    speed: str = ""
    eta: str = ""


# chat_id -> Job (one running job per chat)
jobs: dict[int, Job] = {}


# ============================================================
# KEYBOARDS
# ============================================================

def platform_keyboard() -> InlineKeyboardMarkup:
    platform_keys = [
        "youtube",
        "twitter",
        "tiktok",
        "instagram",
        "facebook",
        "reddit",
        "linkedin",
        "other",
    ]
    buttons = [
        InlineKeyboardButton(
            text=f"{PLATFORMS[key]['icon']} {PLATFORMS[key]['label']}",
            callback_data=f"platform:{key}",
        )
        for key in platform_keys
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="⬅️ Home", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def available_video_heights(info: dict) -> list[int]:
    heights = {
        int(item["height"])
        for item in info.get("formats", [])
        if item.get("vcodec") not in {None, "none"}
        and item.get("height")
        and str(item["height"]).isdigit()
    }
    return sorted(heights, reverse=True)


def format_keyboard(info: dict) -> InlineKeyboardMarkup:
    heights = available_video_heights(info)
    # Keep the Telegram UI compact while exposing the actual resolutions yt-dlp
    # reported for this URL. The downloader still falls back if a stream is too
    # large for Telegram.
    quality_buttons = [
        InlineKeyboardButton(text="⚡ Default", callback_data="format:default")
    ]
    quality_buttons.extend(
        InlineKeyboardButton(text=f"🎬 {height}p", callback_data=f"format:mp4:{height}")
        for height in heights[:6]
    )

    rows = [quality_buttons[index : index + 2] for index in range(0, len(quality_buttons), 2)]
    rows.append([InlineKeyboardButton(text="🎵 MP3", callback_data="format:mp3")])
    rows.append([InlineKeyboardButton(text="⬅️ Back", callback_data="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Cancel", callback_data="cancel")]
        ]
    )


def download_again_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬇️ Download another", callback_data="download_again")],
            [InlineKeyboardButton(text="🏠 Home", callback_data="menu")],
        ]
    )


def back_keyboard(destination: str = "menu") -> InlineKeyboardMarkup:
    if destination == "platforms":
        label = "⬅️ Supported platforms"
    else:
        destination = "menu"
        label = "⬅️ Home"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data=destination)]
        ]
    )


# ============================================================
# PROGRESS DISPLAY
# ============================================================

def progress_bar(percent: int, length: int = 18) -> str:
    filled = int(length * percent / 100)
    return "▓" * filled + "░" * (length - filled)


def format_bytes(value: int | float | None) -> str:
    if not value:
        return "0 B"

    units = ("B", "KB", "MB", "GB")
    number = float(value)
    for unit in units:
        if number < 1000 or unit == units[-1]:
            return f"{number:.1f} {unit}" if unit != "B" else f"{int(number)} B"
        number /= 1000
    return f"{number:.1f} GB"


def format_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def preview_text(info: dict, platform: str) -> str:
    title = info.get("title") or "Untitled"
    author = info.get("uploader") or info.get("channel") or "Unknown"
    duration = format_duration(info.get("duration"))
    heights = available_video_heights(info)
    height_text = ", ".join(f"{height}p" for height in heights[:6]) or "best available"
    estimated = info.get("filesize_approx") or info.get("filesize")
    size_text = f"\n📦 Approx. size: {format_bytes(estimated)}" if estimated else ""

    lines = [
        f"{PLATFORMS.get(platform, PLATFORMS['other'])['icon']} <b>{html.escape(title)}</b>",
        f"👤 {html.escape(author)}",
    ]
    if duration:
        lines.append(f"⏱ {duration}")
    lines.append(f"🎬 Video: {html.escape(height_text)}{size_text}")
    lines.append("\nChoose an output:")
    return "\n".join(lines)


def format_progress(job: Job, elapsed: float) -> str:
    details = []
    if job.downloaded:
        if job.total:
            details.append(f"📦 {format_bytes(job.downloaded)} / {format_bytes(job.total)}")
        else:
            details.append(f"📦 {format_bytes(job.downloaded)}")
    if job.speed:
        details.append(f"⚡ {job.speed}")
    if job.eta:
        details.append(f"⌛ ETA {job.eta}")

    progress = (
        f"⚙️ <b>{html.escape(job.stage)}</b>\n\n"
        f"<code>{progress_bar(job.percent)}</code> <b>{job.percent}%</b>\n\n"
        f"⏱ {elapsed:.0f}s"
    )
    return progress + ("\n" + " · ".join(details) if details else "")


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
        job.downloaded = downloaded
        job.total = total

        speed = data.get("speed")
        job.speed = f"{format_bytes(speed)}/s" if speed else ""
        eta = data.get("eta")
        job.eta = format_duration(eta) if eta is not None else ""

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
    preferred_height: int | None = None,
    fallback_heights: list[int] | None = None,
) -> Path:
    if output_format == "mp3":
        return download_sync(url, "mp3", None, out_dir, job)

    if preferred_height:
        heights = [preferred_height] + [
            height
            for height in (fallback_heights or MP4_HEIGHTS)
            if height < preferred_height
        ]
    else:
        heights = list(fallback_heights or MP4_HEIGHTS)

    heights.extend(
        height for height in MP4_HEIGHTS if height not in heights
    )

    for height in heights:
        job.percent = 0
        job.stage = f"Downloading {height}p"
        job.downloaded = 0
        job.total = 0
        job.speed = ""
        job.eta = ""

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
    if "login" in lowered or "authentication" in lowered or "private" in lowered:
        return (
            "This post requires a public link or login cookies. "
            "Private and access-controlled media cannot be downloaded."
        )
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

def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬇️ Download Video", callback_data="download")],
            [InlineKeyboardButton(text="🌐 Supported platforms", callback_data="platforms")],
        ]
    )


def main_menu_text() -> str:
    return (
        f"👋 <b>{APP_NAME}</b>\n"
        f"Developed by {DEVELOPER_NAME}\n\n"
        "Download videos and audio from YouTube and social media.\n\n"
        "Choose Download Video and paste a link. The platform is detected automatically."
    )


def supported_platforms_text() -> str:
    return (
        "🌐 <b>Supported platforms</b>\n\n"
        "Choose a platform only when you want link validation. "
        "Download Video can detect it automatically."
    )


@router.message(CommandStart())
async def start_handler(message: Message, state: FSMContext):
    await state.clear()

    await message.answer(
        main_menu_text(),
        reply_markup=main_menu_keyboard(),
    )


@router.callback_query(F.data == "menu")
async def menu_handler(callback: CallbackQuery, state: FSMContext):
    await state.clear()

    await callback.message.edit_text(
        main_menu_text(),
        reply_markup=main_menu_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "download")
async def download_menu_handler(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await state.set_state(DownloadStates.waiting_link)
    await state.update_data(
        platform=None,
        prompt_message_id=callback.message.message_id,
        back_target="menu",
    )

    await callback.message.edit_text(
        "⬇️ <b>Download Video</b>\n\n"
        "Send a YouTube or social-media link. I’ll detect the platform and show "
        "the available formats.",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "download_again")
async def download_again_handler(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await state.set_state(DownloadStates.waiting_link)

    # Remove the old action row so the completed media message stays clean.
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    prompt = await callback.message.answer(
        "⬇️ <b>Download another</b>\n\nSend the next YouTube or social-media link.",
        reply_markup=back_keyboard(),
    )
    await state.update_data(
        platform=None,
        prompt_message_id=prompt.message_id,
        back_target="menu",
    )
    await callback.answer()


@router.callback_query(F.data == "platforms")
async def platforms_handler(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        supported_platforms_text(),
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
    await state.update_data(
        platform=platform,
        prompt_message_id=callback.message.message_id,
        back_target="platforms",
    )

    await callback.message.edit_text(
        f"{config['icon']} <b>{config['label']}</b>\n\nSend the video link.",
        reply_markup=back_keyboard("platforms"),
    )
    await callback.answer()


# ============================================================
# LINK
# ============================================================

@router.message(DownloadStates.waiting_link, F.text)
async def link_handler(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    selected_platform = data.get("platform")
    prompt_message_id = data.get("prompt_message_id")
    back_target = data.get("back_target", "menu")
    url = message.text.strip()
    platform = detect_platform(url)

    if not platform:
        await message.answer("❌ Send a valid http(s) media link.")
        return

    if selected_platform and selected_platform != "other" and platform != selected_platform:
        await message.answer(
            f"❌ That is not a valid {PLATFORMS[selected_platform]['label']} link."
        )
        return

    status = await message.answer("🔎 Analyzing the link...")
    await safe_delete_message(bot, message.chat.id, prompt_message_id)

    try:
        info = await asyncio.to_thread(fetch_info_sync, url)
    except Exception as error:
        logger.warning("Metadata lookup failed: %s", error)
        await status.edit_text(
            f"⚠️ {html.escape(friendly_error(error))}",
            reply_markup=back_keyboard(back_target),
        )
        return

    if info.get("is_live"):
        await status.edit_text(
            "⚠️ Live streams are not supported.",
            reply_markup=back_keyboard(back_target),
        )
        return

    duration = info.get("duration") or 0
    if MAX_DURATION_SECONDS and duration > MAX_DURATION_SECONDS:
        await status.edit_text(
            "⚠️ This video is too long for this bot.",
            reply_markup=back_keyboard(back_target),
        )
        return

    title = info.get("title") or "Untitled"
    author = info.get("uploader") or info.get("channel") or "Unknown"

    platform = platform or selected_platform or "other"
    await state.update_data(
        url=url,
        platform=platform,
        title=title,
        author=author,
        duration=duration,
        available_heights=available_video_heights(info),
        source_message_id=message.message_id,
        preview_message_id=None,
        back_target=back_target,
    )
    await state.set_state(DownloadStates.waiting_format)

    thumbnail = info.get("thumbnail")
    if thumbnail:
        # The analysis message already exists above this point. Remove and
        # recreate it after the thumbnail so the final order is:
        # thumbnail -> preview/processing/download controls.
        await safe_delete_message(bot, message.chat.id, status.message_id)
        try:
            preview_message = await message.answer_photo(
                thumbnail,
                caption=f"🖼 <b>{html.escape(title)}</b>",
            )
            await state.update_data(preview_message_id=preview_message.message_id)
        except Exception as error:
            logger.debug("Thumbnail preview unavailable: %s", error)

        await message.answer(
            preview_text(info, platform),
            reply_markup=format_keyboard(info),
        )
    else:
        await status.edit_text(
            preview_text(info, platform),
            reply_markup=format_keyboard(info),
        )


# ============================================================
# FORMAT -> DOWNLOAD -> UPLOAD
# ============================================================

@router.callback_query(DownloadStates.waiting_format, F.data.startswith("format:"))
async def format_handler(callback: CallbackQuery, state: FSMContext, bot: Bot):
    format_parts = callback.data.split(":")
    output_format = format_parts[1]
    selected_height = None
    fallback_heights = None

    if output_format == "default":
        output_format = "mp4"
        data = await state.get_data()
        available_heights = data.get("available_heights") or []
        selected_height = available_heights[0] if available_heights else None
        fallback_heights = available_heights

    if output_format == "mp4" and len(format_parts) == 3:
        if format_parts[2] != "best":
            try:
                selected_height = int(format_parts[2])
            except ValueError:
                await callback.answer("Invalid quality.")
                return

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
    source_message_id = data.get("source_message_id")
    preview_message_id = data.get("preview_message_id")
    back_target = data.get("back_target", "menu")
    if fallback_heights is None:
        fallback_heights = data.get("available_heights") or None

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

    temp_dir = Path(tempfile.mkdtemp(prefix="inwit_"))

    try:
        async with job_slots:
            if job.cancel_event.is_set():
                raise CancelledByUser()

            job.stage = "Starting"
            worker = asyncio.create_task(
                asyncio.to_thread(
                    download_with_ladder_sync,
                    url,
                    output_format,
                    temp_dir,
                    job,
                    selected_height,
                    fallback_heights,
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
                reply_markup=download_again_keyboard(),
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
                reply_markup=download_again_keyboard(),
                request_timeout=600,
            )

        await status.delete()
        await safe_delete_message(bot, chat_id, preview_message_id)
        await safe_delete_message(bot, chat_id, source_message_id)

    except CancelledByUser:
        logger.info("Job cancelled by user in chat %s", chat_id)

    except yt_dlp.utils.DownloadError as error:
        # yt-dlp wraps exceptions raised inside hooks.
        if job.cancel_event.is_set():
            logger.info("Job cancelled by user in chat %s", chat_id)
        else:
            logger.error("Download failed: %s", error)
            await safe_edit(
                status,
                f"❌ {html.escape(friendly_error(error))}",
                back_target,
            )

    except Exception as error:
        if job.cancel_event.is_set():
            logger.info("Job cancelled by user in chat %s", chat_id)
        else:
            logger.exception("Processing failed")
            await safe_edit(
                status,
                f"❌ {html.escape(friendly_error(error))}",
                back_target,
            )

    finally:
        jobs.pop(chat_id, None)
        shutil.rmtree(temp_dir, ignore_errors=True)


async def safe_edit(message: Message, text: str, back_target: str = "menu"):
    try:
        await message.edit_text(text, reply_markup=back_keyboard(back_target))
    except Exception:
        try:
            await message.answer(text, reply_markup=back_keyboard(back_target))
        except Exception:
            pass


async def safe_delete_message(bot: Bot, chat_id: int, message_id: int | None):
    if not message_id:
        return

    try:
        await bot.delete_message(chat_id, message_id)
    except Exception:
        # The message may already be gone, or Telegram may not allow deleting
        # an incoming message in the current chat type.
        pass


# ============================================================
# CANCEL
# ============================================================

@router.callback_query(F.data == "back")
async def back_handler(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    back_target = data.get("back_target", "menu")
    await state.clear()

    if back_target == "platforms":
        await callback.message.edit_text(
            supported_platforms_text(),
            reply_markup=platform_keyboard(),
        )
    else:
        await callback.message.edit_text(
            main_menu_text(),
            reply_markup=main_menu_keyboard(),
        )
    await callback.answer()

@router.callback_query(F.data == "cancel")
async def cancel_handler(callback: CallbackQuery, state: FSMContext, bot: Bot):
    chat_id = callback.message.chat.id
    data = await state.get_data()
    back_target = data.get("back_target", "menu")

    job = jobs.get(chat_id)
    if job:
        job.cancel_event.set()

    await state.clear()
    await safe_delete_message(bot, chat_id, data.get("preview_message_id"))

    await callback.message.edit_text(
        "❌ <b>Cancelled</b>",
        reply_markup=back_keyboard(back_target),
    )
    await callback.answer("Cancelled.")


# ============================================================
# FALLBACK
# ============================================================

@router.message(F.text)
async def fallback_handler(message: Message, state: FSMContext, bot: Bot):
    # Keep the primary experience low-friction: a URL sent immediately after
    # opening the chat should enter the same metadata/format flow as the menu.
    if detect_platform(message.text):
        await state.set_state(DownloadStates.waiting_link)
        await state.update_data(
            platform=None,
            prompt_message_id=None,
            back_target="menu",
        )
        await link_handler(message, state, bot)
        return

    await message.answer("Use /start to open INWIT, then send a YouTube or social-media link.")


# ============================================================
# MAIN
# ============================================================

class IPv4TelegramSession(AiohttpSession):
    """Prefer IPv4 because some Windows networks advertise broken IPv6 routes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._connector_init["family"] = socket.AF_INET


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


async def configure_bot_profile(bot: Bot):
    if not MAIN_LOGO.exists():
        logger.warning("Bot profile logo not found: %s", MAIN_LOGO)
        return

    try:
        await bot.set_my_profile_photo(
            InputProfilePhotoStatic(photo=FSInputFile(MAIN_LOGO)),
            request_timeout=60,
        )
        logger.info("Bot profile photo updated from %s", MAIN_LOGO.name)
    except Exception as error:
        # A profile-photo update should never prevent the downloader from
        # starting when the Bot API is temporarily unavailable.
        logger.warning("Could not update bot profile photo: %s", error)


async def main():
    check_dependencies()

    bot = Bot(
        token=BOT_TOKEN,
        session=IPv4TelegramSession(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(router)

    me = await bot.get_me()
    await configure_bot_profile(bot)
    logger.info("%s started as @%s", APP_NAME, me.username)

    try:
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()
        logger.info("%s stopped.", APP_NAME)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped.")
