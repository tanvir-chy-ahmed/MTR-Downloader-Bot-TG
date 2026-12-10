# INWIT — Media Utility & Downloader Bot

INWIT is a Telegram media downloader built with Python, Aiogram and yt-dlp. The current development focus is a reliable YouTube and social-media download flow:

- YouTube metadata and thumbnail preview.
- Dynamic video resolutions reported by yt-dlp.
- MP4 download with a Telegram-size quality fallback ladder.
- MP3 extraction with FFmpeg.
- X, TikTok, Instagram, Facebook, Reddit and LinkedIn links.
- Other HTTP(S) URLs supported by yt-dlp can be tried through the “Other yt-dlp sites” option.
- Real download progress, speed, ETA and cancellation.
- Per-chat job protection, bounded global concurrency and temporary-file cleanup.

## Setup

1. Create or activate the included Python 3.13 virtual environment.
2. Install dependencies:

   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. Install FFmpeg and ensure both `ffmpeg` and `ffprobe` are on `PATH`:

   ```powershell
   winget install Gyan.FFmpeg
   ```

4. Configure the Telegram token using either `BOT_TOKEN` or `secrets.json`:

   ```json
   {
     "bot_token": "YOUR_TELEGRAM_BOT_TOKEN"
   }
   ```

5. Start the bot:

   ```powershell
   .\.venv\Scripts\python.exe main.py
   ```

Node.js or Deno is recommended for current YouTube extraction support. A Netscape-format `cookies.txt` can be configured with `"cookies_file"` in `secrets.json` when a public URL requires authentication, but private or access-controlled content is not bypassed.

## Verification

Run the focused helper tests with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The larger converter, document, audio-lab, image-lab, task-history and settings modules from the PRD remain planned work. The downloader path is the first implementation slice.
