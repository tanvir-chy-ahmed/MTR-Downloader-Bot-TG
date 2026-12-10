# INWIT setup guide for Windows

This guide is for someone who has never run a Python project before. You only need to do the installation steps once.

## 1. Install the tools

Open **PowerShell**. If your Windows has `winget`, paste these commands one at a time:

```powershell
winget install --id Git.Git -e
winget install --id Python.Python.3.13 -e
winget install Gyan.FFmpeg
```

Close PowerShell and open it again after the installations finish. If `winget` is not available, install Git, Python 3.13 or newer, and FFmpeg from their normal Windows installers. During Python installation, enable **Add Python to PATH**.

Node.js is recommended for YouTube downloads. Install it if it is not already installed:

```powershell
winget install OpenJS.NodeJS.LTS
```

## 2. Download the project

Paste this into PowerShell:

```powershell
cd $HOME
if (Test-Path ".\MTR-Downloader-Bot-TG\.git") {
    Set-Location ".\MTR-Downloader-Bot-TG"
    git pull
} else {
    git clone https://github.com/tanvir-chy-ahmed/MTR-Downloader-Bot-TG.git
    Set-Location ".\MTR-Downloader-Bot-TG"
}
```

## 3. Create the project environment

Run these commands inside the project folder:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The project uses its own `.venv` folder so it does not interfere with other Python programs on your computer.

## 4. Add your Telegram bot token

Open a simple text editor from PowerShell:

```powershell
notepad .\secrets.json
```

Paste this into Notepad and replace the placeholder with the token from **@BotFather**:

```json
{
  "bot_token": "PASTE_YOUR_BOTFATHER_TOKEN_HERE"
}
```

Save the file and close Notepad. Do not share this file or commit it to GitHub.

## 5. Start the bot

Make sure `main_logo.png` is still beside `main.py`, then run:

```powershell
.\.venv\Scripts\python.exe .\main.py
```

The bot will start polling Telegram and will try to set `main_logo.png` as its Telegram profile photo. Leave this PowerShell window open while the bot is running. Press `Ctrl+C` to stop it.

## 6. Check the installation

These commands should each print version information:

```powershell
py --version
ffmpeg -version
ffprobe -version
node --version
```

Run the helper tests with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Starting the bot again later

Open PowerShell and run:

```powershell
cd "$HOME\MTR-Downloader-Bot-TG"
.\.venv\Scripts\python.exe .\main.py
```

## Common problems

- **`py` is not recognized:** reinstall Python and enable **Add Python to PATH**, then reopen PowerShell.
- **`ffmpeg` or `ffprobe` is not recognized:** close and reopen PowerShell after installing FFmpeg. If it still fails, FFmpeg was not added to PATH.
- **No bot token found:** check that the file is named exactly `secrets.json`, not `secrets.json.txt`, and that it is beside `main.py`.
- **YouTube warning:** make sure Node.js is installed, then reopen PowerShell and start the bot again.
