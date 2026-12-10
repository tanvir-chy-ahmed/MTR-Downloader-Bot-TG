# INWIT — Telegram Media Downloader Bot

INWIT is a Telegram bot that downloads video or audio from YouTube and many popular websites. You do not need to be a programmer to run it.

It supports YouTube, X/Twitter, TikTok, Instagram, Facebook, Reddit, LinkedIn and other sites supported by yt-dlp. It can download MP4 video or MP3 audio, show progress, and clean up temporary files.

## Before you start

You need a Telegram bot token. To get one:

1. Open Telegram and search for **@BotFather**.
2. Send `/newbot` and follow the instructions.
3. Copy the token that BotFather gives you. Keep it private.

The setup script will ask for this token and save it safely in `secrets.json`. That file is ignored by Git and will not be uploaded to GitHub.

## Easiest setup: Termux on Android

Install Termux from a trusted official source, open it, and paste this whole block:

```bash
pkg update -y
pkg install -y git
cd "$HOME"
if [ -d "MTR-Downloader-Bot-TG/.git" ]; then
  cd MTR-Downloader-Bot-TG
  git pull
else
  git clone https://github.com/tanvir-chy-ahmed/MTR-Downloader-Bot-TG.git
  cd MTR-Downloader-Bot-TG
fi
bash setup.sh
```

You do **not** need to install Python first. `setup.sh` installs Python, FFmpeg, Node.js, Rust build tools, the project packages and everything else that is needed. Termux may take several minutes to compile one dependency the first time. It then asks for your BotFather token and starts the bot.

Keep Termux open while the bot is running. Press `Ctrl+C` to stop it.

## Easiest setup: Linux

For Ubuntu or Debian, paste this whole block into Terminal:

```bash
sudo apt-get update
sudo apt-get install -y git
cd "$HOME"
if [ -d "MTR-Downloader-Bot-TG/.git" ]; then
  cd MTR-Downloader-Bot-TG
  git pull
else
  git clone https://github.com/tanvir-chy-ahmed/MTR-Downloader-Bot-TG.git
  cd MTR-Downloader-Bot-TG
fi
bash setup.sh
```

The script also supports common Linux package managers such as Fedora/RHEL (`dnf`), Arch (`pacman`) and Alpine (`apk`). It installs Python, pip, a Python virtual environment, FFmpeg and Node.js automatically.

If the project is already downloaded, run this from the project folder:

```bash
bash setup.sh
```

The first run installs everything. Later runs reuse the existing virtual environment and start the bot quickly.

To install without starting the bot immediately:

```bash
bash setup.sh --setup-only
```

## Windows

Windows has a separate beginner-friendly guide here:

**[Open the Windows setup guide](WINDOWS.md)**

## The logo

Keep `main_logo.png` in the same folder as `main.py`. The bot uses this image automatically when it starts and tries to set it as the Telegram bot profile photo. The setup script checks that the image is present before starting.

## Manual configuration

If you do not want the setup script to ask for the token, create a file named `secrets.json` beside `main.py`:

```json
{
  "bot_token": "PASTE_YOUR_BOTFATHER_TOKEN_HERE"
}
```

You can also set the `BOT_TOKEN` environment variable. Never post your token in chat, screenshots or GitHub.

## Run tests

On Linux or Termux:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

On Windows, use the command shown in [WINDOWS.md](WINDOWS.md).

## Troubleshooting

- **No bot token found:** run `bash setup.sh` again and enter the token from BotFather.
- **`pydantic-core` / Android API error:** update the project with `git pull`, then run `bash setup.sh` again. The updated script installs Rust and sets the Android API level automatically; the first build can take several minutes.
- **FFmpeg not found:** close and reopen the terminal, then run `bash setup.sh` again. FFmpeg and `ffprobe` must be available on the system PATH.
- **YouTube extraction warning:** the setup script installs Node.js. If YouTube still blocks a public link, try another link or configure a Netscape-format `cookies.txt` using `"cookies_file"` in `secrets.json`. Private or access-controlled content is not bypassed.
- **The bot stops when the terminal closes:** run it inside `tmux`, `screen` or a server service if you need it to stay online.

The larger converter, document, audio-lab, image-lab, task-history and settings modules from the PRD remain planned work. The downloader path is the first implementation slice.
