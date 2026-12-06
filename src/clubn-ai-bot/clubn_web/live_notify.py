"""Discord announcements for the creators' lives and new YouTube videos, to replace Streamcord. No AI.

It runs inside the live checker's loop (live.py), on the streams and uploads it already found for every
creator of the database, so it costs no extra Twitch / YouTube calls.

Lives (LIVE_ANNOUNCE_CHANNEL_ID, #ahora_en_directo)
    When a creator has been live for LIVE_ANNOUNCE_GRACE_MIN minutes, the bot reads the channel's messages since
    the stream started. If any of them already links that Twitch channel / YouTube video (Streamcord, the creator
    themselves...), it stays quiet; otherwise it posts the announcement. Each stream (Twitch stream id, YouTube
    video id) is handled once, also across restarts.

New YouTube videos (YT_UPLOADS_CHANNEL_ID, #vuestras_creaciones_youtube)
    Regular uploads (not lives or past lives) in the newest uploads of each creator's channel. The first time a
    channel is checked, what is already there is only remembered, so adding a creator never floods the channel.
    A video older than YT_UPLOADS_MAX_AGE_HOURS is never posted, and one somebody already posted is skipped.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import time

import discord

from . import config

log = logging.getLogger(__name__)

# What both channels need, as Discord's channel settings name it.
NEEDED = {"view_channel": "View Channel", "read_message_history": "Read Message History",
          "send_messages": "Send Messages", "embed_links": "Embed Links"}

MAX_POSTS_PER_TICK = 5          # a safety net, never reached in normal use
LIVE_MAX_AGE_H = 12             # a stream that started longer ago than this is never announced

SCHEMA = """
CREATE TABLE IF NOT EXISTS live_announced (
    key        TEXT PRIMARY KEY,   -- tw:<stream id> | yt:<video id>
    how        TEXT NOT NULL,      -- posted | already | old
    message_id INTEGER,
    at         REAL
);
CREATE TABLE IF NOT EXISTS yt_uploads_seen (
    video_id   TEXT PRIMARY KEY,
    channel_id TEXT,
    how        TEXT NOT NULL,      -- posted | already | old | baseline
    message_id INTEGER,
    at         REAL
);
CREATE TABLE IF NOT EXISTS yt_channels_seen (
    channel_id TEXT PRIMARY KEY,
    at         REAL
);
"""


# ----------------------------------------------------------------------------- pure helpers

def stream_key(s: dict) -> str:
    if s["platform"] == "twitch":
        return f"tw:{s.get('stream_id') or s['login'] + ':' + (s.get('started') or '')}"
    return f"yt:{s['video']}"


def parse_time(iso: str) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def already_announced(s: dict, texts: list[str]) -> bool:
    """True when one of the messages already links this stream."""
    if s["platform"] == "twitch":
        rx = re.compile(rf"twitch\.tv/{re.escape(s['login'])}(?![A-Za-z0-9_])", re.I)
    else:
        rx = re.compile(re.escape(s["video"]) + "|" + re.escape(s.get("channel") or s["video"]))
    return any(rx.search(t or "") for t in texts)


def already_posted(video_id: str, texts: list[str]) -> bool:
    rx = re.compile(rf"(?<![\w-]){re.escape(video_id)}(?![\w-])")
    return any(rx.search(t or "") for t in texts)


def live_message(s: dict) -> str:
    plat = "Twitch" if s["platform"] == "twitch" else "YouTube"
    head = (s.get("game") or s.get("title") or "").strip().replace("\n", " ")[:150]
    return ("## 📢 Atención 📢\n\n"
            f"🎬 <@{s['discord_id']}> acaba de empezar directo en {plat}\n"
            + (f"### {head}\n" if head else "")
            + "**¡Pásate YA por su canal para darle apoyo!**\n\n"
            f"{s['url']}")


def upload_message(v: dict) -> str:
    return ("**Uno de nuestros creadores de Club Ñ ha publicado un vídeo en YouTube**\n"
            f"<@{v['discord_id']}> ha publicado {v['url']}\n"
            "¡No olvidéis darle vuestro apoyo con un me gusta, un comentario y compartiéndolo!")


def message_text(m: discord.Message) -> str:
    parts = [m.content or ""]
    for e in m.embeds:
        parts += [e.url or "", e.title or "", e.description or "", getattr(e.author, "url", None) or ""]
    for row in getattr(m, "components", []) or []:
        for c in getattr(row, "children", []) or []:
            parts.append(getattr(c, "url", None) or "")
    return "\n".join(parts)


# ----------------------------------------------------------------------------- the notifier

class Notifier:
    def __init__(self, client, now=time.time) -> None:
        self.client, self.now = client, now
        self.first_seen: dict[str, float] = {}
        self._warned: dict[str, float] = {}
        with self._conn() as c:
            c.executescript(SCHEMA)

    @staticmethod
    def _conn():
        from . import db
        return db._conn()

    # -- state --------------------------------------------------------------------
    def _done(self, table: str, col: str, key: str) -> bool:
        with self._conn() as c:
            return c.execute(f"SELECT 1 FROM {table} WHERE {col}=?", (key,)).fetchone() is not None

    def _mark_live(self, key: str, how: str, message_id: int | None = None) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO live_announced VALUES (?, ?, ?, ?)", (key, how, message_id, self.now()))

    def _mark_video(self, vid: str, channel: str, how: str, message_id: int | None = None) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO yt_uploads_seen VALUES (?, ?, ?, ?, ?)",
                      (vid, channel, how, message_id, self.now()))

    def _channels_seen(self) -> set[str]:
        with self._conn() as c:
            return {r[0] for r in c.execute("SELECT channel_id FROM yt_channels_seen")}

    # -- discord ------------------------------------------------------------------
    async def _channel(self, cid: int):
        return self.client.get_channel(cid) or await self.client.fetch_channel(cid)

    async def recent_texts(self, cid: int, after: dt.datetime | None = None, limit: int = 100) -> list[str]:
        ch = await self._channel(cid)
        return [message_text(m) async for m in ch.history(limit=limit, after=after)]

    async def send(self, cid: int, text: str) -> int:
        ch = await self._channel(cid)
        m = await ch.send(text, allowed_mentions=discord.AllowedMentions.none())
        return m.id

    # -- the job ------------------------------------------------------------------
    async def tick(self, streams: list[dict], uploads: list[dict] | None, checked_channels: set[str] | None = None) -> dict:
        """streams: who is live now. uploads / checked_channels: from a YouTube check that just ran, else None."""
        out = {"lives": [], "uploads": []}
        if config.LIVE_ANNOUNCE_ENABLED and config.LIVE_ANNOUNCE_CHANNEL_ID:
            out["lives"] = await self._guard("lives", config.LIVE_ANNOUNCE_CHANNEL_ID, self._lives(streams))
        if config.YT_UPLOADS_ENABLED and config.YT_UPLOADS_CHANNEL_ID and uploads is not None:
            out["uploads"] = await self._guard("uploads", config.YT_UPLOADS_CHANNEL_ID,
                                               self._uploads(uploads, checked_channels or set()))
        return out

    async def _guard(self, what: str, cid: int, coro) -> list[str]:
        """A missing permission is logged once an hour, naming the channel and exactly what is missing.
        Nothing is marked as done, so the post goes out on the next check after the permission is granted."""
        try:
            return await coro
        except discord.Forbidden as e:
            if self.now() - self._warned.get(what, 0) > 3600:
                self._warned[what] = self.now()
                name, missing = await self.missing_permissions(cid)
                log.warning("live_notify: Fulgencio cannot use #%s (%s) for %s: missing %s. Give its role these "
                            "permissions in that channel; nothing is lost, it posts on the next check. (%s)",
                            name, cid, what, ", ".join(missing) or "a permission Discord did not name", e)
            return []

    async def missing_permissions(self, cid: int) -> tuple[str, list[str]]:
        """The channel's name and which of the permissions this needs the bot lacks there."""
        try:
            ch = await self._channel(cid)
            perms = ch.permissions_for(ch.guild.me)
        except Exception:
            return str(cid), list(NEEDED.values())
        return getattr(ch, "name", str(cid)), [label for attr, label in NEEDED.items() if not getattr(perms, attr)]

    async def _lives(self, streams: list[dict]) -> list[str]:
        now, posted = self.now(), []
        live_keys = {stream_key(s) for s in streams}
        self.first_seen = {k: v for k, v in self.first_seen.items() if k in live_keys}
        for s in streams:
            k = stream_key(s)
            if self._done("live_announced", "key", k):
                continue
            if now - self.first_seen.setdefault(k, now) < config.LIVE_ANNOUNCE_GRACE_MIN * 60:
                continue
            started = parse_time(s.get("started") or "")
            if started and (dt.datetime.now(dt.timezone.utc) - started).total_seconds() > LIVE_MAX_AGE_H * 3600:
                self._mark_live(k, "old")
                continue
            if len(posted) >= MAX_POSTS_PER_TICK:
                break
            after = (started or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(minutes=15)
            if already_announced(s, await self.recent_texts(config.LIVE_ANNOUNCE_CHANNEL_ID, after=after)):
                self._mark_live(k, "already")
                continue
            mid = await self.send(config.LIVE_ANNOUNCE_CHANNEL_ID, live_message(s))
            self._mark_live(k, "posted", mid)
            posted.append(s["name"])
            log.info("live_notify: announced %s (%s), nobody else had", s["name"], s["url"])
        return posted

    async def _uploads(self, uploads: list[dict], checked: set[str]) -> list[str]:
        seen_channels = self._channels_seen()
        new_channels = (checked | {u["channel"] for u in uploads}) - seen_channels
        for u in uploads:  # first look at a channel: remember what is there, post nothing
            if u["channel"] in new_channels and not self._done("yt_uploads_seen", "video_id", u["video"]):
                self._mark_video(u["video"], u["channel"], "baseline")
        if new_channels:
            with self._conn() as c:
                c.executemany("INSERT OR IGNORE INTO yt_channels_seen VALUES (?, ?)",
                              [(ch, self.now()) for ch in new_channels])
        posted, texts = [], None
        for u in sorted(uploads, key=lambda u: u.get("published") or ""):
            if u["channel"] in new_channels or self._done("yt_uploads_seen", "video_id", u["video"]):
                continue
            pub = parse_time(u.get("published") or "")
            if not pub or (dt.datetime.now(dt.timezone.utc) - pub).total_seconds() > config.YT_UPLOADS_MAX_AGE_HOURS * 3600:
                self._mark_video(u["video"], u["channel"], "old")
                continue
            if len(posted) >= MAX_POSTS_PER_TICK:
                break
            if texts is None:
                texts = await self.recent_texts(config.YT_UPLOADS_CHANNEL_ID, limit=100)
            if already_posted(u["video"], texts):
                self._mark_video(u["video"], u["channel"], "already")
                continue
            mid = await self.send(config.YT_UPLOADS_CHANNEL_ID, upload_message(u))
            self._mark_video(u["video"], u["channel"], "posted", mid)
            texts.append(u["url"])
            posted.append(f"{u['name']}: {u['title']}")
            log.info("live_notify: posted new video of %s: %s", u["name"], u["url"])
        return posted
