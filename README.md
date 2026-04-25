# Groovy2

A Discord music bot for private servers. Plays audio from YouTube with queue management, shuffle with related song discovery, loop modes, and volume control.

## Commands

### Playback
| Command | Description |
|---|---|
| `!play <name or URL>` | Search and play a song, or add it to the queue |
| `!playnext <name>` | Add a song to the front of the queue |
| `!search <name>` | Show 4 results — type `1`, `2`, `3` or `4` to pick |
| `!np` | Show current song with progress bar, loop, shuffle and volume status |
| `!skip` | Skip the current song |
| `!pause` | Pause or resume playback |
| `!stop` | Stop playback, clear the queue and leave the voice channel |
| `!volume <0-100>` | Set playback volume |

### Queue
| Command | Description |
|---|---|
| `!queue` | Show the current queue (numbered) |
| `!clear` | Clear the queue without stopping the current song |
| `!delete <number>` | Remove a song from the queue by its position |
| `!move <from> <to>` | Reorder a song in the queue |

### Modes
| Command | Description |
|---|---|
| `!shuffle` | Toggle shuffle — when ON, plays a related song when the queue runs out |
| `!loop` | Cycle loop modes: Off → Single (repeat current) → Queue (repeat all) → Off |

### Aliases
`!p` · `!pn` · `!s` · `!q` · `!next` · `!del` · `!mv` · `!vol` · `!l`

---

## Limits
- Max **2 `!play` / `!search`** commands per minute per user
- Songs over **7 minutes** are rejected
- Bot **auto-disconnects** after 5 minutes with no one in the voice channel

---

## Running locally

### Requirements
- Python 3.10+
- FFmpeg

### 1. Install FFmpeg

**Windows (PowerShell as Administrator):**
```powershell
winget install Gyan.FFmpeg
```
Restart your terminal after installing.

**macOS:**
```bash
brew install ffmpeg
```

**Linux (Ubuntu/Debian):**
```bash
sudo apt install ffmpeg
```

### 2. Clone and install dependencies
```bash
git clone https://github.com/FerreyraLautaro/Groovy2.git
cd Groovy2
pip install -r requirements.txt
```

### 3. Create your Discord bot

1. Go to [discord.com/developers/applications](https://discord.com/developers/applications)
2. Create a new application and go to the **Bot** section
3. Click **Reset Token** and copy the token
4. Enable **Message Content Intent** under *Privileged Gateway Intents*
5. Invite the bot using **OAuth2 → URL Generator**:
   - Scopes: `bot`
   - Permissions: `Send Messages`, `Connect`, `Speak`, `Read Message History`

### 4. Configure environment
```bash
cp .env.example .env
```
Edit `.env` and paste your token:
```
DISCORD_TOKEN=your_token_here
```

### 5. Run
```bash
python bot.py
```

---

## Deploying to a server (always-on)

### Option A — Railway (simplest)

1. Push this repo to GitHub
2. Go to [railway.app](https://railway.app) and create a new project from your GitHub repo
3. Add an environment variable: `DISCORD_TOKEN=your_token`
4. Railway will deploy automatically on every push

### Option B — Linux VPS (Hetzner, DigitalOcean, etc.)

```bash
# Install dependencies
sudo apt update && sudo apt install python3-pip ffmpeg -y
pip install -r requirements.txt

# Run with pm2 so it restarts automatically
npm install -g pm2
pm2 start bot.py --interpreter python3 --name groovy2
pm2 save
pm2 startup
```

To update the bot after changes:
```bash
git pull
pm2 restart groovy2
```

---

## Tech stack

- [discord.py](https://discordpy.readthedocs.io/) — Discord API wrapper
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) — YouTube audio extraction
- [FFmpeg](https://ffmpeg.org/) — Audio processing
- [PyNaCl](https://pypi.org/project/PyNaCl/) — Voice encryption
