"""Streamcord replacement: live announcements, new YouTube videos, and article links -> creator database."""
import asyncio
import datetime as dt
import importlib
import sqlite3
import sys
import types

import pytest


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mods(tmp_path):
    """clubn_web.live / live_notify on a stand-in config, without leaving clubn_web.config cached for other tests."""
    before = {k: v for k, v in sys.modules.items() if k == "clubn_web" or k.startswith("clubn_web.")}
    for k in before:
        del sys.modules[k]
    cfg = types.ModuleType("clubn_web.config")
    cfg.__dict__.update(
        DISCORD_TOKEN="t", LIVE_DB_CHANNEL_ID=1, TIMEZONE="Europe/Madrid", YOUTUBE_API_KEY="", TWITCH_CLIENT_ID="",
        TWITCH_CLIENT_SECRET="", LIVE_YT_FEED_ITEMS=4, LIVE_YT_INTERVAL_MIN=6, LIVE_ENABLED=True, LIVE_PAGE_ID=0,
        LIVE_ANNOUNCE_ENABLED=True, LIVE_ANNOUNCE_CHANNEL_ID=810, LIVE_ANNOUNCE_GRACE_MIN=5,
        YT_UPLOADS_ENABLED=True, YT_UPLOADS_CHANNEL_ID=1073, YT_UPLOADS_MAX_AGE_HOURS=48)
    sys.modules["clubn_web.config"] = cfg
    importlib.import_module("clubn_web").config = cfg
    live = importlib.import_module("clubn_web.live")
    notify = importlib.import_module("clubn_web.live_notify")
    path = tmp_path / "state.db"

    def conn():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c

    notify.Notifier._conn = staticmethod(conn)
    live._skip_conn = lambda: (lambda c: (c.executescript(live.SKIP_SCHEMA), c)[1])(conn())
    yield types.SimpleNamespace(live=live, notify=notify, cfg=cfg)
    for k in [k for k in sys.modules if k == "clubn_web" or k.startswith("clubn_web.")]:
        del sys.modules[k]
    sys.modules.update(before)


class FakeNotifier:
    """Notifier with Discord replaced by lists."""

    def __init__(self, notify, history=None):
        self.clock = [1000.0]
        self.n = notify.Notifier(client=None, now=lambda: self.clock[0])
        self.history = history if history is not None else {}
        self.sent = []

        async def recent_texts(cid, after=None, limit=100):
            return list(self.history.get(cid, []))

        async def send(cid, text):
            self.sent.append((cid, text))
            self.history.setdefault(cid, []).append(text)
            return len(self.sent)

        self.n.recent_texts, self.n.send = recent_texts, send


def now_iso(minutes_ago=0):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)).isoformat()


def tw(login="villiloves", sid="111", started=None):
    return {"platform": "twitch", "key": f"tw-{login}", "login": login, "stream_id": sid, "discord_id": "7",
            "name": "VilliJuega", "url": f"https://www.twitch.tv/{login}", "title": "Chisme", "game": "Just Chatting",
            "started": started or now_iso(1)}


def test_live_waits_for_grace_then_posts_once(mods):
    f = FakeNotifier(mods.notify)
    assert run(f.n.tick([tw()], None)) == {"lives": [], "uploads": []}  # first seen: wait
    f.clock[0] += 5 * 60
    assert run(f.n.tick([tw()], None))["lives"] == ["VilliJuega"]
    cid, text = f.sent[0]
    assert cid == 810 and "<@7>" in text and "https://www.twitch.tv/villiloves" in text and "Just Chatting" in text
    f.clock[0] += 600
    run(f.n.tick([tw()], None))
    assert len(f.sent) == 1  # same stream: never again, also after a restart (state is in SQLite)
    g = FakeNotifier(mods.notify, f.history)
    g.clock[0] = f.clock[0]
    run(g.n.tick([tw()], None)); g.clock[0] += 600; run(g.n.tick([tw()], None))
    assert g.sent == []


def test_live_already_announced_by_streamcord(mods):
    f = FakeNotifier(mods.notify, {810: ["## 📢 Atención 📢 ... https://www.twitch.tv/VilliLoves"]})
    run(f.n.tick([tw()], None)); f.clock[0] += 400
    assert run(f.n.tick([tw()], None))["lives"] == [] and f.sent == []


def test_other_login_with_same_prefix_does_not_count(mods):
    f = FakeNotifier(mods.notify, {810: ["https://www.twitch.tv/villiloves2"]})
    run(f.n.tick([tw()], None)); f.clock[0] += 400
    assert len(run(f.n.tick([tw()], None))["lives"]) == 1


def test_new_stream_of_same_creator_is_announced_again(mods):
    f = FakeNotifier(mods.notify)
    run(f.n.tick([tw(sid="1")], None)); f.clock[0] += 400; run(f.n.tick([tw(sid="1")], None))
    f.history[810] = []  # the channel moved on
    run(f.n.tick([tw(sid="2")], None)); f.clock[0] += 400; run(f.n.tick([tw(sid="2")], None))
    assert len(f.sent) == 2


def test_very_old_stream_is_not_announced(mods):
    f = FakeNotifier(mods.notify)
    old = tw(started=now_iso(13 * 60))
    run(f.n.tick([old], None)); f.clock[0] += 400
    assert run(f.n.tick([old], None))["lives"] == [] and f.sent == []


def up(vid, channel="UCaaaaaaaaaaaaaaaaaaaaaa", minutes_ago=10):
    return {"video": vid, "channel": channel, "discord_id": "9", "name": "Kinkinauta", "title": f"Vídeo {vid}",
            "published": now_iso(minutes_ago), "url": f"https://www.youtube.com/watch?v={vid}"}


def test_uploads_baseline_then_new_video(mods):
    f = FakeNotifier(mods.notify)
    ch = "UCaaaaaaaaaaaaaaaaaaaaaa"
    assert run(f.n.tick([], [up("old1"), up("old2")], {ch}))["uploads"] == []  # first look: remember only
    assert run(f.n.tick([], [up("new1"), up("old1")], {ch}))["uploads"] == ["Kinkinauta: Vídeo new1"]
    assert f.sent[0][0] == 1073 and "watch?v=new1" in f.sent[0][1] and "<@9>" in f.sent[0][1]
    run(f.n.tick([], [up("new1")], {ch}))
    assert len(f.sent) == 1


def test_channel_checked_without_uploads_still_gets_a_baseline(mods):
    f = FakeNotifier(mods.notify)
    ch = "UCbbbbbbbbbbbbbbbbbbbbbb"
    run(f.n.tick([], [], {ch}))  # only lives in its feed the first time
    assert run(f.n.tick([], [up("v1", ch)], {ch}))["uploads"] == ["Kinkinauta: Vídeo v1"]


def test_upload_already_posted_or_too_old(mods):
    ch = "UCaaaaaaaaaaaaaaaaaaaaaa"
    f = FakeNotifier(mods.notify, {1073: ["@Joako85 ha publicado https://youtube.com/shorts/new1"]})
    run(f.n.tick([], [], {ch}))
    assert run(f.n.tick([], [up("new1"), up("old9", minutes_ago=49 * 60)], {ch}))["uploads"] == []
    assert f.sent == []


def test_no_youtube_check_this_tick_means_no_upload_work(mods):
    f = FakeNotifier(mods.notify)
    assert run(f.n.tick([], None, None))["uploads"] == []


def test_switches_off(mods):
    mods.cfg.LIVE_ANNOUNCE_ENABLED = False
    mods.cfg.YT_UPLOADS_ENABLED = False
    f = FakeNotifier(mods.notify)
    run(f.n.tick([tw()], [up("a")], {"UCaaaaaaaaaaaaaaaaaaaaaa"})); f.clock[0] += 400
    run(f.n.tick([tw()], [up("b")], {"UCaaaaaaaaaaaaaaaaaaaaaa"}))
    assert f.sent == []


# ---------- article links -> creator database ----------

class FakeDB:
    def __init__(self, live, records):
        self.records = {k: live.normalize_record(v) for k, v in records.items()}
        self.saved = []

    async def save(self, rec):
        self.saved.append(rec)
        self.records[str(rec["discord_id"])] = rec
        return rec


def test_sync_article_links(mods):
    live = mods.live
    db = FakeDB(live, {"1": {"discord_id": "1", "name": "Cazador", "twitch": "cazador121"},
                       "2": {"discord_id": "2", "name": "Taberu", "twitch": "taberufenix"},
                       "5": {"discord_id": "5", "name": "Quitado"}})
    rows = [
        {"discord_id": 7, "display_name": "VilliJuega", "links": {"twitch": "https://www.twitch.tv/villiloves"}},
        {"discord_id": 2, "display_name": "Taberu", "links": {"twitch": "https://www.twitch.tv/elixird20"}},  # kept
        {"discord_id": 3, "display_name": "Escalope", "links": {"twitch": "https://www.twitch.tv/cazador121"}},  # other's
        {"discord_id": 1, "display_name": "Cazador", "links": {"youtube": "https://www.youtube.com/@caz"}},
        {"discord_id": 5, "display_name": "Quitado", "links": {"twitch": "https://www.twitch.tv/quitado"}},  # mod removed
        {"discord_id": 6, "display_name": "Roto", "links": {"youtube": "https://www.youtube.com/@roto"}},
    ]
    calls = []

    async def resolve(url):
        calls.append(url)
        return "UC" + "c" * 22 if "caz" in url else None

    unresolved = set()
    changed = run(live.sync_article_links(db, rows, {("5", "twitch")}, resolve=resolve, unresolved=unresolved))
    assert changed == ["VilliJuega", "Cazador"]
    assert db.records["7"]["twitch"] == "villiloves" and db.records["7"]["name"] == "VilliJuega"
    assert db.records["2"]["twitch"] == "taberufenix"
    assert "3" not in db.records and db.records["5"]["twitch"] is None
    assert db.records["1"]["twitch"] == "cazador121" and db.records["1"]["youtube_channel_id"] == "UC" + "c" * 22
    assert unresolved == {"https://www.youtube.com/@roto"}
    calls.clear()
    assert run(live.sync_article_links(db, rows, {("5", "twitch")}, resolve=resolve, unresolved=unresolved)) == []
    assert calls == []  # nothing left to do, dead link not scraped again


def test_skip_marks(mods):
    live = mods.live
    live.set_skip(5, "twitch", True)
    assert live.skipped() == {("5", "twitch")}
    live.set_skip(5, "twitch", False)
    assert live.skipped() == set()


def test_youtube_at_uc_url_needs_no_lookup(mods):
    assert run(mods.live.resolve_youtube("https://www.youtube.com/@UCetIVPAAklMMiDsLtN-TPew")) == "UCetIVPAAklMMiDsLtN-TPew"


def test_missing_permission_marks_nothing(mods):
    import discord
    f = FakeNotifier(mods.notify)

    async def forbidden(cid, text):
        raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")

    async def missing(cid):
        return "ahora_en_directo", ["Send Messages"]

    ok_send, f.n.send, f.n.missing_permissions = f.n.send, forbidden, missing
    run(f.n.tick([tw()], None)); f.clock[0] += 400
    assert run(f.n.tick([tw()], None))["lives"] == []
    f.n.send = ok_send
    assert run(f.n.tick([tw()], None))["lives"] == ["VilliJuega"]
