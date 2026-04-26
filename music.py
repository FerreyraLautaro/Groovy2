import asyncio
import random
import re
import time
from collections import deque

import discord
import yt_dlp
from discord.ext import commands, tasks

# ── yt-dlp config ──────────────────────────────────────────────────────────────

YTDL_FLAT = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "extract_flat": True,
}

YTDL_STREAM = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "extractor_args": {"youtube": {"player_client": ["android", "web"]}},
}

FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}

IDLE_TIMEOUT = 300  # seconds before auto-disconnect


# ── Helpers ────────────────────────────────────────────────────────────────────


def _extract_video_id(url: str) -> str:
    match = re.search(r"(?:v=|youtu\.be/)([a-zA-Z0-9_-]{11})", url)
    return match.group(1) if match else ""


def _song_from_entry(entry: dict) -> "Song":
    video_id = entry.get("id") or _extract_video_id(entry.get("url", ""))
    webpage_url = (
        entry.get("webpage_url")
        or entry.get("url")
        or f"https://www.youtube.com/watch?v={video_id}"
    )
    return Song(
        title=entry.get("title", "Unknown"),
        webpage_url=webpage_url,
        duration=entry.get("duration") or 0,
        video_id=video_id,
    )


def _progress_bar(elapsed: float, total: float, length: int = 20) -> str:
    if not total:
        return "░" * length
    filled = min(int(length * elapsed / total), length)
    return "█" * filled + "░" * (length - filled)


def _fmt_time(seconds: int) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


# ── Data classes ───────────────────────────────────────────────────────────────


class Song:
    def __init__(self, title: str, webpage_url: str, duration: int = 0, video_id: str = ""):
        self.title = title
        self.webpage_url = webpage_url
        self.duration = duration
        self.video_id = video_id

    def duration_str(self) -> str:
        if not self.duration:
            return "?:??"
        m, s = divmod(int(self.duration), 60)
        return f"{m}:{s:02d}"

    def thumbnail_url(self) -> str:
        if self.video_id:
            return f"https://img.youtube.com/vi/{self.video_id}/mqdefault.jpg"
        return ""

    async def get_stream_url(self) -> str:
        loop = asyncio.get_event_loop()
        with yt_dlp.YoutubeDL(YTDL_STREAM) as ydl:
            info = await loop.run_in_executor(
                None, lambda: ydl.extract_info(self.webpage_url, download=False)
            )
        return info["url"]


class GuildPlayer:
    def __init__(self):
        self.queue: deque[Song] = deque()
        self.current: Song | None = None
        self.voice_client: discord.VoiceClient | None = None
        self.source: discord.PCMVolumeTransformer | None = None
        self.text_channel: discord.TextChannel | None = None
        self.pending_search: dict[int, list[Song]] = {}  # channel_id -> results

        self.shuffle: bool = False
        self.loop_mode: str = "off"   # "off" | "single" | "queue"
        self.volume: float = 0.5

        self.start_time: float = 0.0
        self.paused_at: float = 0.0
        self.total_paused: float = 0.0
        self.idle_since: float | None = None
        self.history: deque[str] = deque(maxlen=10)  # video_ids of last 10 played songs

    def elapsed(self) -> float:
        if self.paused_at:
            return self.paused_at - self.start_time - self.total_paused
        return time.time() - self.start_time - self.total_paused


# ── Cog ────────────────────────────────────────────────────────────────────────


class Music(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self._idle_check.start()

    def cog_unload(self):
        self._idle_check.cancel()

    def get_player(self, guild_id: int) -> GuildPlayer:
        if guild_id not in self.players:
            self.players[guild_id] = GuildPlayer()
        return self.players[guild_id]

    # ── Auto-disconnect ────────────────────────────────────────────────────────

    @tasks.loop(seconds=60)
    async def _idle_check(self):
        for guild_id, player in list(self.players.items()):
            if not player.voice_client or not player.voice_client.is_connected():
                continue

            humans = [m for m in player.voice_client.channel.members if not m.bot]

            if not humans:
                if player.idle_since is None:
                    player.idle_since = time.time()
                elif time.time() - player.idle_since >= IDLE_TIMEOUT:
                    if player.text_channel:
                        await player.text_channel.send("👋 No one in the channel — leaving.")
                    player.queue.clear()
                    player.current = None
                    await player.voice_client.disconnect()
                    player.voice_client = None
                    player.idle_since = None
            else:
                player.idle_since = None

    @_idle_check.before_loop
    async def _before_idle_check(self):
        await self.bot.wait_until_ready()

    # ── YouTube helpers ────────────────────────────────────────────────────────

    async def _yt_search(self, query: str, count: int = 1) -> list[Song]:
        loop = asyncio.get_event_loop()
        with yt_dlp.YoutubeDL(YTDL_FLAT) as ydl:
            info = await loop.run_in_executor(
                None, lambda: ydl.extract_info(f"ytsearch{count}:{query}", download=False)
            )
        entries = info.get("entries", [info])
        return [_song_from_entry(e) for e in entries if e]

    async def _yt_url(self, url: str) -> Song | None:
        loop = asyncio.get_event_loop()
        with yt_dlp.YoutubeDL(YTDL_FLAT) as ydl:
            try:
                info = await loop.run_in_executor(
                    None, lambda: ydl.extract_info(url, download=False)
                )
            except Exception:
                return None
        return _song_from_entry(info)

    async def _get_related(self, song: Song, history: deque) -> Song | None:
        if not song.video_id:
            return None

        # Rotate seed: 70% chance to use a random song from history instead of current
        # This forces the radio playlist to start from a different artist
        seed_id = song.video_id
        history_list = [vid for vid in history if vid != song.video_id]
        if history_list and random.random() < 0.7:
            seed_id = random.choice(history_list)
            print(f"[shuffle] Using history seed instead of current song")

        radio_url = f"https://www.youtube.com/watch?v={seed_id}&list=RD{seed_id}"
        loop = asyncio.get_event_loop()
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "playlistend": 15,
            "noplaylist": False,
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = await loop.run_in_executor(
                    None, lambda: ydl.extract_info(radio_url, download=False)
                )
            entries = info.get("entries", [])
            blocked = set(history) | {song.video_id}

            # Skip first entry (it's the seed song) and prefer deeper positions for variety
            candidates = [e for e in entries[1:] if e and e.get("id") not in blocked]
            if candidates:
                # Pick randomly from the deeper half of candidates for more variety
                pool = candidates[len(candidates) // 2:] or candidates
                return _song_from_entry(random.choice(pool))

            # Fallback: any entry that isn't the current song
            for entry in entries[1:]:
                if entry and entry.get("id") != song.video_id:
                    return _song_from_entry(entry)

        except Exception as e:
            print(f"[shuffle] Related video fetch failed: {e}")

        return None

    # ── Playback core ──────────────────────────────────────────────────────────

    def _after_play(self, guild_id: int, error: Exception | None):
        if error:
            print(f"[audio] Playback error: {error}")
        asyncio.run_coroutine_threadsafe(self._next(guild_id), self.bot.loop)

    async def _next(self, guild_id: int):
        player = self.get_player(guild_id)

        if not player.voice_client or not player.voice_client.is_connected():
            return

        if player.loop_mode == "single" and player.current:
            player.queue.appendleft(player.current)
        elif player.loop_mode == "queue" and player.current:
            player.queue.append(player.current)
        elif player.shuffle and not player.queue and player.current:
            related = await self._get_related(player.current, player.history)
            if related and player.text_channel:
                player.queue.append(related)
                await player.text_channel.send(
                    f"🔀 Shuffle — adding similar: **{related.title}**"
                )

        if not player.queue:
            player.current = None
            return

        await self._play(guild_id)

    async def _play(self, guild_id: int):
        player = self.get_player(guild_id)

        if not player.queue:
            return

        song = player.queue.popleft()
        player.current = song
        if song.video_id:
            player.history.append(song.video_id)

        try:
            stream_url = await song.get_stream_url()
            source = discord.PCMVolumeTransformer(
                discord.FFmpegPCMAudio(stream_url, **FFMPEG_OPTIONS),
                volume=player.volume,
            )
            player.source = source
            player.start_time = time.time()
            player.paused_at = 0.0
            player.total_paused = 0.0

            player.voice_client.play(source, after=lambda e: self._after_play(guild_id, e))

            if player.text_channel:
                embed = self._now_playing_embed(player, song)
                await player.text_channel.send(embed=embed)

        except Exception as e:
            if player.text_channel:
                await player.text_channel.send(f"❌ Error playing **{song.title}**: {e}")
            await self._next(guild_id)

    def _now_playing_embed(self, player: GuildPlayer, song: Song) -> discord.Embed:
        embed = discord.Embed(
            title="🎵 Now Playing",
            description=f"**{song.title}**",
            color=0x1DB954,
        )
        if song.thumbnail_url():
            embed.set_thumbnail(url=song.thumbnail_url())

        loop_labels = {"off": "❌ Off", "single": "🔂 Single", "queue": "🔁 Queue"}
        embed.add_field(name="Duration", value=song.duration_str(), inline=True)
        embed.add_field(name="Loop", value=loop_labels[player.loop_mode], inline=True)
        embed.add_field(name="Volume", value=f"{int(player.volume * 100)}%", inline=True)
        return embed

    # ── Voice helpers ──────────────────────────────────────────────────────────

    async def _ensure_voice(self, ctx: commands.Context) -> bool:
        if not ctx.author.voice:
            await ctx.send("❌ You need to be in a voice channel.")
            return False

        player = self.get_player(ctx.guild.id)
        player.text_channel = ctx.channel

        if not player.voice_client or not player.voice_client.is_connected():
            player.voice_client = await ctx.author.voice.channel.connect()
        elif player.voice_client.channel != ctx.author.voice.channel:
            await player.voice_client.move_to(ctx.author.voice.channel)

        return True

    # ── Commands ───────────────────────────────────────────────────────────────

    @commands.command(name="play", aliases=["p"])
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def cmd_play(self, ctx: commands.Context, *, query: str):
        if not await self._ensure_voice(ctx):
            return

        player = self.get_player(ctx.guild.id)
        msg = await ctx.send(f"🔍 Searching: **{query}**")

        is_url = query.startswith("http")
        songs = ([await self._yt_url(query)] if is_url else await self._yt_search(query, count=1))
        songs = [s for s in songs if s]

        if not songs:
            return await msg.edit(content="❌ No results found.")

        song = songs[0]

        if song.duration and song.duration > 480:
            return await msg.edit(
                content=f"❌ **{song.title}** is too long ({song.duration_str()}). Max 7 minutes."
            )

        player.queue.append(song)

        if not player.voice_client.is_playing() and not player.voice_client.is_paused():
            await msg.edit(content=f"🎵 Loading: **{song.title}**")
            await self._play(ctx.guild.id)
        else:
            await msg.edit(
                content=f"✅ Added to queue: **{song.title}** [{song.duration_str()}] (position {len(player.queue)})"
            )

    @commands.command(name="playnext", aliases=["pn"])
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def cmd_playnext(self, ctx: commands.Context, *, query: str):
        """Add a song to the front of the queue."""
        if not await self._ensure_voice(ctx):
            return

        player = self.get_player(ctx.guild.id)
        msg = await ctx.send(f"🔍 Searching: **{query}**")

        songs = await self._yt_search(query, count=1)

        if not songs:
            return await msg.edit(content="❌ No results found.")

        song = songs[0]

        if song.duration and song.duration > 480:
            return await msg.edit(
                content=f"❌ **{song.title}** is too long ({song.duration_str()}). Max 7 minutes."
            )

        player.queue.appendleft(song)

        if not player.voice_client.is_playing() and not player.voice_client.is_paused():
            await msg.edit(content=f"🎵 Loading: **{song.title}**")
            await self._play(ctx.guild.id)
        else:
            await msg.edit(content=f"⏫ Playing next: **{song.title}** [{song.duration_str()}]")

    @commands.command(name="search", aliases=["s"])
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def cmd_search(self, ctx: commands.Context, *, query: str):
        if not await self._ensure_voice(ctx):
            return

        msg = await ctx.send(f"🔍 Searching: **{query}**")
        songs = await self._yt_search(query, count=4)

        if not songs:
            return await msg.edit(content="❌ No results found.")

        player = self.get_player(ctx.guild.id)
        player.pending_search[ctx.channel.id] = songs

        lines = ["**Search Results** — type `1`, `2`, `3` or `4` to select:\n"]
        for i, song in enumerate(songs, 1):
            lines.append(f"`{i}.` {song.title}  [{song.duration_str()}]")

        await msg.edit(content="\n".join(lines))

    @commands.command(name="np", aliases=["nowplaying"])
    async def cmd_np(self, ctx: commands.Context):
        """Show the current song with progress bar."""
        player = self.get_player(ctx.guild.id)

        if not player.current:
            return await ctx.send("❌ Nothing is playing.")

        song = player.current
        elapsed = max(0.0, player.elapsed())

        if song.duration:
            elapsed = min(elapsed, song.duration)
            bar = _progress_bar(elapsed, song.duration)
            progress = f"`{bar}` {_fmt_time(elapsed)} / {song.duration_str()}"
        else:
            progress = f"⏱ {_fmt_time(elapsed)} elapsed"

        status = "⏸️ Paused" if (player.voice_client and player.voice_client.is_paused()) else "▶️ Playing"

        embed = discord.Embed(
            title=status,
            description=f"**{song.title}**",
            color=0x1DB954,
        )
        if song.thumbnail_url():
            embed.set_thumbnail(url=song.thumbnail_url())

        embed.add_field(name="Progress", value=progress, inline=False)

        loop_labels = {"off": "❌ Off", "single": "🔂 Single", "queue": "🔁 Queue"}
        embed.add_field(name="Loop", value=loop_labels[player.loop_mode], inline=True)
        embed.add_field(name="Shuffle", value="🔀 ON" if player.shuffle else "❌ OFF", inline=True)
        embed.add_field(name="Volume", value=f"{int(player.volume * 100)}%", inline=True)

        await ctx.send(embed=embed)

    @commands.command(name="skip", aliases=["next"])
    async def cmd_skip(self, ctx: commands.Context):
        player = self.get_player(ctx.guild.id)
        if player.voice_client and player.voice_client.is_playing():
            player.voice_client.stop()
            await ctx.send("⏭️ Skipped.")
        else:
            await ctx.send("❌ Nothing is playing.")

    @commands.command(name="pause")
    async def cmd_pause(self, ctx: commands.Context):
        player = self.get_player(ctx.guild.id)
        vc = player.voice_client

        if not vc:
            return await ctx.send("❌ Not connected to a voice channel.")
        if vc.is_playing():
            vc.pause()
            player.paused_at = time.time()
            await ctx.send("⏸️ Paused.")
        elif vc.is_paused():
            vc.resume()
            player.total_paused += time.time() - player.paused_at
            player.paused_at = 0.0
            await ctx.send("▶️ Resumed.")
        else:
            await ctx.send("❌ Nothing is playing.")

    @commands.command(name="stop")
    async def cmd_stop(self, ctx: commands.Context):
        player = self.get_player(ctx.guild.id)

        if not player.voice_client:
            return await ctx.send("❌ Not connected.")

        player.queue.clear()
        player.current = None
        player.voice_client.stop()
        await player.voice_client.disconnect()
        player.voice_client = None
        await ctx.send("⏹️ Stopped. Queue cleared.")

    @commands.command(name="loop", aliases=["l"])
    async def cmd_loop(self, ctx: commands.Context):
        """Cycle loop modes: off → single → queue → off."""
        player = self.get_player(ctx.guild.id)
        modes = ["off", "single", "queue"]
        player.loop_mode = modes[(modes.index(player.loop_mode) + 1) % len(modes)]

        labels = {
            "off":    "❌ Loop **OFF**",
            "single": "🔂 Loop **Single** — current song repeats",
            "queue":  "🔁 Loop **Queue** — entire queue repeats",
        }
        await ctx.send(labels[player.loop_mode])

    @commands.command(name="volume", aliases=["vol"])
    async def cmd_volume(self, ctx: commands.Context, level: int):
        """Set volume 0-100."""
        if not 0 <= level <= 100:
            return await ctx.send("❌ Volume must be between 0 and 100.")

        player = self.get_player(ctx.guild.id)
        player.volume = level / 100

        if player.source:
            player.source.volume = player.volume

        await ctx.send(f"🔊 Volume set to **{level}%**.")

    @commands.command(name="queue", aliases=["q"])
    async def cmd_queue(self, ctx: commands.Context):
        player = self.get_player(ctx.guild.id)

        if not player.current and not player.queue:
            return await ctx.send("📭 Queue is empty.")

        lines = []
        if player.current:
            lines.append(f"**Now playing:** {player.current.title} [{player.current.duration_str()}]")

        if player.queue:
            lines.append(f"\n**Up next** ({len(player.queue)} songs):")
            for i, song in enumerate(list(player.queue)[:10], 1):
                lines.append(f"`{i}.` {song.title}  [{song.duration_str()}]")
            if len(player.queue) > 10:
                lines.append(f"*...and {len(player.queue) - 10} more*")

        loop_labels = {"off": "❌ Off", "single": "🔂 Single", "queue": "🔁 Queue"}
        lines.append(f"\nLoop: {loop_labels[player.loop_mode]}  |  Shuffle: {'🔀 ON' if player.shuffle else '❌ OFF'}")
        await ctx.send("\n".join(lines))

    @commands.command(name="clear")
    async def cmd_clear(self, ctx: commands.Context):
        """Clear the queue without stopping the current song."""
        player = self.get_player(ctx.guild.id)
        player.queue.clear()
        await ctx.send("🗑️ Queue cleared.")

    @commands.command(name="delete", aliases=["del", "remove"])
    async def cmd_delete(self, ctx: commands.Context, position: int):
        player = self.get_player(ctx.guild.id)

        if not player.queue:
            return await ctx.send("📭 Queue is empty.")
        if position < 1 or position > len(player.queue):
            return await ctx.send(f"❌ Invalid position. Queue has {len(player.queue)} songs.")

        queue_list = list(player.queue)
        removed = queue_list.pop(position - 1)
        player.queue = deque(queue_list)

        await ctx.send(f"🗑️ Removed `{position}.` **{removed.title}** from the queue.")

    @commands.command(name="move", aliases=["mv"])
    async def cmd_move(self, ctx: commands.Context, from_pos: int, to_pos: int):
        """Move a song in the queue: !move <from> <to>"""
        player = self.get_player(ctx.guild.id)

        n = len(player.queue)
        if not player.queue:
            return await ctx.send("📭 Queue is empty.")
        if not (1 <= from_pos <= n) or not (1 <= to_pos <= n):
            return await ctx.send(f"❌ Positions must be between 1 and {n}.")
        if from_pos == to_pos:
            return await ctx.send("❌ Same position.")

        queue_list = list(player.queue)
        song = queue_list.pop(from_pos - 1)
        queue_list.insert(to_pos - 1, song)
        player.queue = deque(queue_list)

        await ctx.send(f"↕️ Moved **{song.title}** from position {from_pos} to {to_pos}.")

    @commands.command(name="shuffle")
    async def cmd_shuffle(self, ctx: commands.Context):
        player = self.get_player(ctx.guild.id)
        player.shuffle = not player.shuffle
        if player.shuffle:
            await ctx.send("🔀 Shuffle **ON** — I'll pick a related song when the queue runs out.")
        else:
            await ctx.send("❌ Shuffle **OFF**.")

    # ── Search selection listener ──────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return

        player = self.get_player(message.guild.id)

        if message.channel.id not in player.pending_search:
            return
        if message.content.strip() not in ("1", "2", "3", "4"):
            return

        songs = player.pending_search.pop(message.channel.id)
        song = songs[int(message.content.strip()) - 1]
        player.queue.append(song)

        if not player.voice_client or not player.voice_client.is_connected():
            if not message.author.voice:
                return await message.channel.send("❌ Join a voice channel first.")
            player.voice_client = await message.author.voice.channel.connect()
            player.text_channel = message.channel

        if not player.voice_client.is_playing() and not player.voice_client.is_paused():
            await message.channel.send(f"🎵 Loading: **{song.title}**")
            await self._play(message.guild.id)
        else:
            await message.channel.send(
                f"✅ Added: **{song.title}** [{song.duration_str()}] (position {len(player.queue)})"
            )

    # ── Help ───────────────────────────────────────────────────────────────────

    @commands.command(name="help", aliases=["h", "commands"])
    async def cmd_help(self, ctx: commands.Context):
        embed = discord.Embed(title="🎵 Groovy2 — Commands", color=0x1DB954)

        embed.add_field(
            name="Playback",
            value=(
                "`!play <name/URL>` — Search and play, or add to queue\n"
                "`!playnext <name>` — Add to the front of the queue\n"
                "`!search <name>` — Show 4 results, type 1-4 to pick\n"
                "`!np` — Show current song with progress bar\n"
                "`!skip` — Skip current song\n"
                "`!pause` — Pause / resume\n"
                "`!stop` — Stop, clear queue, leave voice channel\n"
                "`!volume <0-100>` — Set volume\n"
                "`!search` — anyone in the channel can type 1-4 to pick"
            ),
            inline=False,
        )

        embed.add_field(
            name="Queue",
            value=(
                "`!queue` — Show the current queue\n"
                "`!clear` — Clear queue (keeps current song playing)\n"
                "`!delete <number>` — Remove a song by its position\n"
                "`!move <from> <to>` — Reorder songs in the queue"
            ),
            inline=False,
        )

        embed.add_field(
            name="Modes",
            value=(
                "`!shuffle` — Toggle shuffle (plays related song when queue runs out)\n"
                "`!loop` — Cycle loop: Off → Single → Queue → Off"
            ),
            inline=False,
        )

        embed.add_field(
            name="Limits",
            value="Max 2 `!play`/`!search` per minute per user. Songs over 8 min are rejected.\nBot auto-disconnects after 5 min with no one in the channel.",
            inline=False,
        )

        embed.add_field(
            name="Aliases",
            value="`!p` play · `!pn` playnext · `!s` search · `!q` queue · `!next` skip · `!del` delete · `!mv` move · `!vol` volume · `!l` loop",
            inline=False,
        )

        await ctx.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Music(bot))
