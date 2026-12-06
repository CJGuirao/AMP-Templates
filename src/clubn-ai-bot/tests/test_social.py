"""Social posts: text limits, routes, the publishing clients (mocked HTTP) and the review flow (fake Discord)."""
import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import discord
import httpx
import pytest

from clubn_bot import social_posts as sp
from clubn_bot.social_networks import (LIMIT, Post, Router, Settings, final_text, fit, hashtag_facets, length,
                                       x_length)


def run(coro):
    return asyncio.run(coro)


# ---------- settings ----------

def test_defaults_are_off_and_in_test_mode():
    s = Settings.from_env({})
    assert s.enabled is False and s.dry_run is True
    assert s.networks == ("x", "bluesky", "threads", "facebook", "instagram", "tiktok")
    assert s.hashtags == "#ClubÑ" and s.wp_categories == ("Creadores_de_contenido", "Eventos")
    assert not any(s.direct(n) for n in s.networks)


def test_settings_parsing():
    s = Settings.from_env({"SOCIAL_ENABLED": "true", "SOCIAL_DRY_RUN": "false", "SOCIAL_NETWORKS": "X, bluesky,nope",
                           "SOCIAL_WP_CATEGORIES": "*", "SOCIAL_HASHTAGS": "ClubÑ, #Gaming", "SOCIAL_POLL_MIN": "x",
                           "SOCIAL_TIKTOK_METHOD": "weird", "BLUESKY_HANDLE": "@club.bsky.social",
                           "BLUESKY_APP_PASSWORD": "pw"})
    assert s.enabled and not s.dry_run and s.networks == ("x", "bluesky") and s.wp_categories == ()
    assert s.hashtags == "#ClubÑ #Gaming" and s.poll_min == 10 and s.tiktok_method == "UPLOAD"
    assert s.bluesky_handle == "club.bsky.social" and s.direct("bluesky") and not s.direct("threads")
    assert "pw" not in repr(s)


# ---------- text ----------

def test_x_counts_links_as_23_and_emoji_double():
    assert x_length("hola https://example.com/a/very/long/path/that/is/long") == 5 + 23
    assert x_length("🎮") == 2


def test_fit_keeps_every_network_within_its_limit():
    url = "https://wp.clubn.online/2026/11/25/un-articulo-con-un-slug-muy-largo/"
    long = ("Conoce a nuestra nueva creadora 🎮 que hace directos de terror cada viernes " * 60) + " #ClubÑ"
    for net in LIMIT:
        t = fit(net, long + " https://evil.example/x", url)
        assert "evil.example" not in t
        assert length(net, final_text(net, t, url)) <= LIMIT[net], net
        assert t.endswith("…")
    assert final_text("x", "hola", url).endswith(url) and final_text("bluesky", "hola", url) == "hola"
    assert "bio" in final_text("instagram", "hola", url)


def test_bluesky_hashtag_facets_use_utf8_byte_offsets():
    text = "Año nuevo en el #ClubÑ y #Gaming."
    facets = hashtag_facets(text)
    raw = text.encode()
    assert [raw[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode() for f in facets] == ["#ClubÑ", "#Gaming"]
    assert facets[0]["features"][0]["tag"] == "ClubÑ"


# ---------- routes and clients ----------

class Recorder:
    def __init__(self, handler):
        self.requests = []
        self.handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def router(settings: Settings, handler) -> tuple[Router, Recorder]:
    rec = Recorder(handler)
    store = {}

    async def no_sleep(_s):
        return None

    r = Router(settings, http=httpx.AsyncClient(transport=httpx.MockTransport(rec)),
               token_store=(store.get, store.__setitem__), sleep=no_sleep)
    return r, rec


POSTIZ_CHANNELS = [{"id": "ig1", "identifier": "instagram", "disabled": False},
                   {"id": "x1", "identifier": "x", "disabled": False},
                   {"id": "tt1", "identifier": "tiktok", "disabled": True}]


def postiz_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    assert request.headers["Authorization"] == "pk"
    if path.endswith("/integrations"):
        return httpx.Response(200, json=POSTIZ_CHANNELS)
    if path.endswith("/upload-from-url"):
        return httpx.Response(200, json={"id": "m1", "path": "https://uploads.postiz.com/m1.jpg"})
    if path.endswith("/posts"):
        return httpx.Response(200, json=[{"postId": "p1", "integration": "x"}])
    return httpx.Response(404)


POST = Post("Conozcamos a Flor", "Directos de terror", "https://wp.clubn.online/flor/", "https://wp.clubn.online/f.jpg")


def test_routes_prefer_direct_then_postiz_then_manual():
    s = Settings(postiz_key="pk", bluesky_handle="h", bluesky_password="p")
    r, _ = router(s, postiz_handler)
    routes = run(r.routes())
    assert routes == {"x": "postiz", "bluesky": "direct", "threads": "manual", "facebook": "manual",
                      "instagram": "postiz", "tiktok": "manual"}  # disabled Postiz channel = manual


def test_dry_run_calls_no_publishing_endpoint():
    r, rec = router(Settings(postiz_key="pk", dry_run=True), postiz_handler)
    res = run(r.publish("x", "hola", POST))
    assert res.ok and res.route == "postiz" and "prueba" in res.detail
    assert all(not q.url.path.endswith(("/posts", "/upload-from-url")) for q in rec.requests)
    assert not run(r.publish("threads", "hola", POST)).ok  # manual is never "done"


def test_postiz_instagram_uploads_the_image_and_sends_the_settings():
    r, rec = router(Settings(postiz_key="pk", dry_run=False), postiz_handler)
    res = run(r.publish("instagram", "Pie de foto #ClubÑ", POST))
    assert res.ok and res.remote_id == "p1"
    body = json.loads(next(q for q in rec.requests if q.url.path.endswith("/posts")).content)
    item = body["posts"][0]
    assert body["type"] == "now" and item["integration"] == {"id": "ig1"}
    assert item["settings"]["__type"] == "instagram" and item["settings"]["post_type"] == "post"
    assert item["value"][0]["image"][0]["path"] == "https://uploads.postiz.com/m1.jpg"
    assert item["value"][0]["content"].endswith("Enlace en la bio.")


def test_postiz_x_text_carries_the_link():
    r, rec = router(Settings(postiz_key="pk", dry_run=False), postiz_handler)
    assert run(r.publish("x", "Nuevo artículo", POST)).ok
    body = json.loads(next(q for q in rec.requests if q.url.path.endswith("/posts")).content)
    assert body["posts"][0]["settings"] == {"__type": "x", "who_can_reply_post": "everyone"}
    assert body["posts"][0]["value"][0]["content"] == "Nuevo artículo\n\nhttps://wp.clubn.online/flor/"
    assert body["posts"][0]["value"][0]["image"][0]["id"] == "m1"  # the picture goes too


def test_instagram_without_image_is_refused_before_any_call():
    r, rec = router(Settings(postiz_key="pk", dry_run=False), postiz_handler)
    res = run(r.publish("instagram", "hola", Post("t", "s", "https://x.y/", None)))
    assert not res.ok and "imagen" in res.detail
    assert all(q.url.path.endswith("/integrations") for q in rec.requests)


def test_bluesky_direct_posts_with_facets_and_link_card():
    def h(request):
        p = request.url.path
        if p.endswith("createSession"):
            return httpx.Response(200, json={"accessJwt": "jwt", "did": "did:plc:1", "handle": "club.bsky.social"})
        if request.url.host == "wp.clubn.online":
            return httpx.Response(200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"})
        if p.endswith("uploadBlob"):
            assert request.headers["Authorization"] == "Bearer jwt"
            return httpx.Response(200, json={"blob": {"$type": "blob", "ref": "b"}})
        if p.endswith("createRecord"):
            return httpx.Response(200, json={"uri": "at://did:plc:1/app.bsky.feed.post/3abc", "cid": "c"})
        return httpx.Response(404)

    r, rec = router(Settings(dry_run=False, bluesky_handle="club.bsky.social", bluesky_password="pw"), h)
    res = run(r.publish("bluesky", "Conoce a Flor #ClubÑ", POST))
    assert res.ok and res.url == "https://bsky.app/profile/club.bsky.social/post/3abc"
    rec_body = json.loads(next(q for q in rec.requests if q.url.path.endswith("createRecord")).content)
    record = rec_body["record"]
    assert record["text"] == "Conoce a Flor #ClubÑ" and record["facets"][0]["features"][0]["tag"] == "ClubÑ"
    assert record["embed"]["external"]["uri"] == POST.url and record["embed"]["external"]["thumb"]["ref"] == "b"


def test_errors_become_a_failed_result_not_an_exception():
    def h(request):
        return httpx.Response(401, json={"error": {"message": "Invalid OAuth access token"}})

    r, _ = router(Settings(dry_run=False, facebook_page_id="1", meta_token="t"), h)
    res = run(r.publish("facebook", "hola", POST))
    assert not res.ok and res.route == "direct" and "Invalid OAuth" in res.detail and "t" != res.detail


def test_threads_token_refresh_is_kept_for_the_same_amp_token():
    def h(request):
        return httpx.Response(200, json={"access_token": "refreshed", "expires_in": 5184000})

    r, _ = router(Settings(dry_run=False, threads_token="original"), h)
    assert r.threads_token() == "original"
    assert run(r.refresh_threads_token())
    assert r.threads_token() == "refreshed"
    r.s.threads_token = "pasted-again-in-amp"  # a new token in AMP wins over the stored copy
    assert r.threads_token() == "pasted-again-in-amp"


def meta_handler(tokens: dict, calls: list):
    """Fake Graph API. tokens: token -> debug_token data."""
    def h(request):
        q, path = request.url.params, request.url.path
        calls.append(path)
        if path.endswith("/debug_token"):
            d = tokens.get(q["input_token"])
            return httpx.Response(200, json={"data": d}) if d else httpx.Response(
                400, json={"error": {"message": "Invalid OAuth access token", "code": 190}})
        if path.endswith("/oauth/access_token"):
            assert q["client_secret"] == "sec" and q["fb_exchange_token"] == "short-user"
            return httpx.Response(200, json={"access_token": "long-user", "expires_in": 5183944})
        if path.endswith("/123"):
            assert q["fields"] == "access_token"
            return httpx.Response(200, json={"access_token": "page-never", "id": "123"})
        return httpx.Response(404, json={})
    return h


META_TOKENS = {"system-user": {"type": "SYSTEM_USER", "is_valid": True, "expires_at": 0},
               "short-user": {"type": "USER", "is_valid": True, "expires_at": 1},
               "long-user": {"type": "USER", "is_valid": True, "expires_at": 2},
               "page-never": {"type": "PAGE", "is_valid": True, "expires_at": 0},
               "page-short": {"type": "PAGE", "is_valid": True, "expires_at": 1795000000}}


def meta_settings(token: str, app: bool = True) -> Settings:
    return Settings(dry_run=False, facebook_page_id="123", instagram_user_id="ig", meta_token=token,
                    meta_app_id="app" if app else "", meta_app_secret="sec" if app else "")


def test_meta_user_token_becomes_a_lasting_page_token_that_survives_restarts():
    calls: list = []
    r, _ = router(meta_settings("short-user"), meta_handler(META_TOKENS, calls))
    status = run(r.ensure_meta_token())
    assert r.meta_token() == "page-never" and "no caduca" in status
    store_get, store_set = r._get, r._set
    # A restart: a new Router on the same stored values uses the stored Page token without asking Meta.
    calls.clear()
    r2 = Router(meta_settings("short-user"), http=r.http, token_store=(store_get, store_set))
    assert r2.meta_token() == "page-never"
    assert "no caduca" in run(r2.ensure_meta_token()) and not any("oauth" in c for c in calls)
    # A new token pasted in AMP wins over the stored one.
    r2.s.meta_token = "page-short"
    assert r2.meta_token() == "page-short"


def test_meta_lasting_page_token_is_kept_as_is():
    calls: list = []
    r, _ = router(meta_settings("page-never", app=False), meta_handler(META_TOKENS, calls))
    assert "no caduca" in run(r.ensure_meta_token()) and r.meta_token() == "page-never"
    assert not any("oauth" in c for c in calls)


def test_meta_expiring_page_token_without_app_secret_warns():
    r, _ = router(meta_settings("page-short", app=False), meta_handler(META_TOKENS, []))
    status = run(r.ensure_meta_token())
    assert status.startswith("⚠️") and "usuario del sistema" in status and r.meta_token() == "page-short"


def test_meta_system_user_token_gives_a_never_expiring_page_token_without_exchange():
    calls: list = []
    r, _ = router(meta_settings("system-user", app=False), meta_handler(META_TOKENS, calls))
    assert run(r.ensure_meta_token()) == "token de Página: no caduca"
    assert r.meta_token() == "page-never" and not any("oauth" in c for c in calls)


def test_meta_user_token_without_app_secret_warns_before_it_expires():
    r, _ = router(meta_settings("short-user", app=False), meta_handler(
        META_TOKENS | {"page-never": {"type": "PAGE", "is_valid": True, "expires_at": 1795000000}}, []))
    assert run(r.ensure_meta_token()).startswith("⚠️ el token de Meta caduca")


def test_meta_dead_token_warns_and_dry_run_does_nothing():
    r, _ = router(meta_settings("dead"), meta_handler(META_TOKENS, []))
    assert run(r.ensure_meta_token()).startswith("⚠️")
    calls: list = []
    r, _ = router(Settings(facebook_page_id="123", meta_token="short-user"), meta_handler(META_TOKENS, calls))
    assert run(r.ensure_meta_token()) == "" and calls == []


# ---------- storage ----------

def test_claim_is_atomic_and_tied_to_the_current_card(tmp_path):
    st = sp.Store(tmp_path / "s.db")
    row = st.save(None, source="wp:1", title="t", status="in_review", review_message_id=10)
    assert not st.claim(row["id"], 99, "publishing")       # an old card
    assert st.claim(row["id"], 10, "publishing")
    assert not st.claim(row["id"], 10, "publishing")       # second click
    st.save(None, source="wp:2", title="t2", status="drafting")
    st.recover()
    assert st.get(row["id"])["status"] == "in_review" and st.by("source", "wp:2")["status"] == "error"


# ---------- review flow with a fake Discord ----------

class FakeMessage:
    _next = 100

    def __init__(self, **kw):
        FakeMessage._next += 1
        self.id = FakeMessage._next
        self.kw = kw
        self.edits = []
        self.embeds = [kw["embed"]] if kw.get("embed") else []

    async def edit(self, **kw):
        self.edits.append(kw)
        if kw.get("embed"):
            self.embeds = [kw["embed"]]


class FakeChannel:
    id = 555

    def __init__(self):
        self.sent: list[FakeMessage] = []

    async def send(self, content=None, **kw):
        m = FakeMessage(content=content, **kw)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid):
        return next(m for m in self.sent if m.id == mid)


class FakeWP:
    base = "https://wp.clubn.online"

    def __init__(self, posts):
        self.posts = posts
        self.copied = []

    async def image(self, url, name):
        if "broken" in url:
            return None
        self.copied.append(url)
        return 900 + len(self.copied), f"https://wp.clubn.online/wp-content/uploads/{name}.jpg"

    async def _req(self, method, path, params=None, **kw):
        if path == "categories":
            return [{"id": 7, "name": "Creadores_de_contenido"}, {"id": 8, "name": "Eventos"}]
        if path == "posts":
            return list(self.posts)
        if path.startswith("media/"):
            return {"mime_type": "image/webp", "source_url": "https://wp/x.webp",
                    "media_details": {"sizes": {"a": {"mime_type": "image/jpeg", "width": 300, "source_url": "https://wp/s.jpg"},
                                                "b": {"mime_type": "image/jpeg", "width": 1200, "source_url": "https://wp/l.jpg"}}}}
        raise AssertionError(path)


def wp_post(pid, hours_ago=1, cat=7):
    when = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_ago)
    return {"id": pid, "link": f"https://wp.clubn.online/p{pid}/", "title": {"rendered": f"Artículo &amp; {pid}"},
            "excerpt": {"rendered": "<p>Entradilla</p>"}, "content": {"rendered": "<p>Texto</p>"},
            "date_gmt": when.strftime("%Y-%m-%dT%H:%M:%S"), "featured_media": 3, "categories": [cat]}


def make_app(tmp_path, posts=(), handler=postiz_handler, **settings):
    s = Settings(postiz_key="pk", **settings)
    ch = FakeChannel()
    calls = []

    async def structured(system, prompt, schema):
        calls.append((system, prompt, schema))
        return schema(**{n: f"Texto {n} " + "muy largo " * 400 for n in schema.model_fields})

    r, rec = router(s, handler)
    app = sp.Social(SimpleNamespace(get_channel=lambda _id: ch), s, sp.Store(tmp_path / "s.db"), r, structured,
                    is_mod=lambda u: True, wp=FakeWP(posts), default_review_channel=555)
    sp._app = app
    return app, ch, calls, rec


def test_draft_posts_a_card_within_discord_limits(tmp_path):
    app, ch, calls, _ = make_app(tmp_path)

    async def go():
        return await app.create(source="manual:1", title="Torneo de Ñ", summary="Este sábado", body="Detalles",
                                link="https://wp.clubn.online/t/", image_url="https://wp/i.jpg")

    row = run(go())
    assert row["status"] == "in_review" and row["review_message_id"] == ch.sent[-1].id
    card = ch.sent[-1].kw
    assert len(card["embed"]) <= 6000 and len(card["embed"].fields) <= 25
    for n, t in row["texts"].items():
        assert length(n, final_text(n, t, row["link"])) <= LIMIT[n]
    system, prompt, schema = calls[0]
    assert "NO escribas enlaces" in system and "#ClubÑ" in prompt and "x=" in prompt
    ids = [c.custom_id for c in card["view"].children]
    assert ids[:4] == [f"social:{a}:{row['id']}" for a in ("publish", "changes", "edit", "dismiss")]


def test_publish_partial_failure_retries_only_what_failed(tmp_path):
    state = {"x_fails": True}

    def h(request):
        if request.url.path.endswith("/posts"):
            body = json.loads(request.content)
            if body["posts"][0]["integration"]["id"] == "x1" and state["x_fails"]:
                return httpx.Response(500, json={"message": "boom"})
        return postiz_handler(request)

    app, ch, _, rec = make_app(tmp_path, handler=h, dry_run=False)
    mod = SimpleNamespace(id=42)

    async def go():
        row = await app.create(source="manual:2", title="T", link="https://wp/t/", image_url="https://wp/i.jpg")
        app.store.save(row["id"], networks=["x", "instagram", "threads"])
        row, lines = await app.publish(row["id"], mod)
        assert row["status"] == "in_review" and row["networks"] == ["x"]  # threads is manual, not "failed"
        assert row["results"]["instagram"]["ok"] and not row["results"]["x"]["ok"]
        state["x_fails"] = False
        assert app.store.claim(row["id"], row["review_message_id"], "publishing")
        row, _ = await app.publish(row["id"], mod)
        return row

    row = run(go())
    assert row["status"] == "done" and row["results"]["x"]["ok"]
    posted = [json.loads(q.content)["posts"][0]["integration"]["id"] for q in rec.requests if q.url.path.endswith("/posts")]
    assert posted.count("ig1") == 1 and posted.count("x1") == 2  # Instagram never posted twice


def test_pending_card_is_reused_and_a_finished_one_starts_a_new_ad(tmp_path):
    app, ch, *_ = make_app(tmp_path)

    async def go():
        row = await app.create(source="wp:9", title="T")
        again = await app.create(source="wp:9", title="T")
        assert again["id"] == row["id"] and len(ch.sent) == 1   # pending: same card
        app.store.save(row["id"], status="done")
        new = await app.create(source="wp:9", title="T")
        assert new["id"] != row["id"] and new["source"].startswith("wp:9:") and new["results"] == {}

    run(go())


def test_rewrite_keeps_feedback_and_replaces_the_card(tmp_path):
    app, ch, calls, _ = make_app(tmp_path)

    async def go():
        row = await app.create(source="manual:3", title="T")
        first = row["review_message_id"]
        assert app.store.claim(row["id"], first, "drafting")
        await app.draft(row["id"], "Mod: menos emojis")
        return first, app.store.get(row["id"])

    first, row = run(go())
    assert row["review_message_id"] != first and row["version"] == 2 and row["feedback"] == ["Mod: menos emojis"]
    assert "menos emojis" in calls[-1][1] and "Textos actuales" in calls[-1][1]
    old = next(m for m in ch.sent if m.id == first)
    assert old.edits[-1]["view"] is None  # old card closed


def test_poll_first_run_is_a_baseline_then_drafts_new_posts(tmp_path):
    app, ch, _, _ = make_app(tmp_path, posts=[wp_post(1), wp_post(2)])

    async def go():
        assert await app.poll() == 0 and not ch.sent       # existing posts are not news
        app.wp.posts = [wp_post(4, hours_ago=100), wp_post(3), wp_post(1), wp_post(2)]
        assert await app.poll() == 1                       # 3 is new; 4 is too old
        assert await app.poll() == 0                       # nothing twice

    run(go())
    row = app.store.by("source", "wp:3")
    assert row["kind"] == "creador" and row["title"] == "Artículo & 3" and row["image_url"] == "https://wp/l.jpg"
    assert app.store.by("source", "wp:4") is None


def test_wp_link_parsing():
    assert sp._wp_post_id("123") == ("id", "123")
    assert sp._wp_post_id("https://wp.clubn.online/?p=55&preview=true") == ("id", "55")
    assert sp._wp_post_id("https://wp.clubn.online/2026/11/flor-y-su-contenido/") == ("slug", "flor-y-su-contenido")


def test_setup_registers_the_mod_commands():
    async def go():
        client = discord.Client(intents=discord.Intents.none())
        client.tree = discord.app_commands.CommandTree(client)
        app = sp.setup(client, structured=None, is_mod=lambda u: True, wp=None, db_path=":memory:",
                       default_review_channel=1, settings=Settings(enabled=True))
        names = {c.name for c in client.tree.get_commands()}
        await app.router.aclose()
        return names

    assert {"anuncia_en_redes", "redes-estado", "redes-tiktok"} <= run(go())


def test_new_settings_defaults():
    s = Settings.from_env({})
    assert s.watch_web is False and s.command_role_ids == frozenset() and s.default_link == "https://clubn.online"
    s = Settings.from_env({"SOCIAL_DEFAULT_LINK": "-", "SOCIAL_COMMAND_ROLE_IDS": "1, 2", "SOCIAL_WATCH_WEB": "true"})
    assert s.default_link == "" and s.command_role_ids == {1, 2} and s.watch_web


# ---------- reading Discord ----------

def att(url, width=1200, ctype="image/png"):
    return SimpleNamespace(url=url, filename=url.rsplit("/", 1)[-1], width=width, content_type=ctype)


def dmsg(mid, text, author="Org", attachments=(), embeds=()):
    return SimpleNamespace(id=mid, content=text, attachments=list(attachments), embeds=list(embeds), thread=None,
                           author=SimpleNamespace(display_name=author),
                           created_at=dt.datetime(2026, 11, 20, 18, 0))


class FakeTextChannel:
    name = "torneo-de-navidad"

    def __init__(self, msgs):
        self.msgs = msgs

    async def fetch_message(self, mid):
        return next(m for m in self.msgs if m.id == mid)

    async def history(self, limit=30, oldest_first=False):
        for m in (self.msgs if oldest_first else self.msgs[::-1])[:limit]:
            yield m


def discord_app(tmp_path, msgs, guild_id=761675353386254336):
    app, ch, calls, rec = make_app(tmp_path)
    ch.guild = SimpleNamespace(id=guild_id)
    src = FakeTextChannel(msgs)
    app.client = SimpleNamespace(get_channel=lambda cid: ch if cid == 555 else src if cid == 42 else None)
    return app, ch, calls, src


MSGS = [dmsg(1, "**Torneo de Navidad** el 20/12 a las 18:00 en Rocket League, apuntaos aquí",
             attachments=[att("https://cdn.discordapp.com/a/cartel.png?ex=1"),
                          att("https://cdn.discordapp.com/a/icon.png", 64)]),
        dmsg(2, "¿Hay premio?", author="Pepe"),
        dmsg(3, "Sí: un juego de Steam", attachments=[att("https://cdn.discordapp.com/a/broken.png")])]


def test_discord_channel_link_reads_text_and_keeps_the_pictures(tmp_path):
    app, ch, calls, _ = discord_app(tmp_path, MSGS)
    data = run(app.from_link("https://discord.com/channels/761675353386254336/42"))
    assert data["source"] == "discord:42:" and data["kind"] == "discord" and data["title"] == "torneo-de-navidad"
    assert "Torneo de Navidad" in data["body"] and "Pepe: ¿Hay premio?" in data["body"]
    # copied into WordPress: the 64px icon is skipped, the copy that failed is dropped
    assert app.wp.copied == ["https://cdn.discordapp.com/a/cartel.png?ex=1"]
    assert data["images"] == ["https://wp.clubn.online/wp-content/uploads/redes-42-1.jpg"]


def test_discord_message_link_and_other_servers(tmp_path):
    app, *_ = discord_app(tmp_path, MSGS)
    data = run(app.from_link("https://discord.com/channels/761675353386254336/42/1"))
    assert data["source"] == "discord:42:1"
    assert data["title"] == "Torneo de Navidad el 20/12 a las 18:00 en Rocket League, apuntaos aquí"
    assert "Pepe" not in data["body"]
    with pytest.raises(RuntimeError, match="otro servidor"):
        run(app.from_link("https://discord.com/channels/1/42/1"))


def test_discord_ad_end_to_end_with_picture_menu(tmp_path):
    msgs = MSGS[:1] + [dmsg(4, "Otro cartel", attachments=[att("https://cdn.discordapp.com/a/cartel2.jpg")])]
    app, ch, calls, _ = discord_app(tmp_path, msgs)

    async def go():
        data = await app.from_link("https://discord.com/channels/761675353386254336/42")
        data["link"] = "https://clubn.online"
        return await app.create(**data, notes="Indicaciones de Mod: destaca el premio")

    row = run(go())
    assert row["status"] == "in_review" and len(row["images"]) == 2 and row["image_url"] == row["images"][0]
    assert "destaca el premio" in calls[0][1] and "texto_de_origen" in calls[0][1]
    card = ch.sent[-1].kw
    ids = [c.custom_id for c in card["view"].children]
    assert f"social:image:{row['id']}" in ids
    assert card["embed"].image.url == row["image_url"] and len(card["embed"]) <= 6000


def test_reply_with_a_picture_sets_the_main_image_without_ai(tmp_path):
    app, ch, calls, _ = discord_app(tmp_path, MSGS)

    async def go():
        row = await app.create(source="discord:42:", title="T")
        reply = SimpleNamespace(author=SimpleNamespace(bot=False, display_name="Mod", mention="@Mod"), content="",
                                reference=SimpleNamespace(message_id=row["review_message_id"]),
                                channel=SimpleNamespace(id=555),
                                attachments=[att("https://cdn.discordapp.com/x/nuevo.jpg")], embeds=[], reactions=[])

        async def add_reaction(e):
            reply.reactions.append(e)

        reply.add_reaction = add_reaction
        assert await app.on_message(reply)
        return app.store.get(row["id"]), reply

    row, reply = run(go())
    assert row["image_url"].endswith("redes-mod-1-1.jpg") and reply.reactions == ["🖼️"]
    assert len(calls) == 1  # no rewrite


def test_without_link_bluesky_and_facebook_post_the_picture():
    def h(request):
        p = request.url.path
        if p.endswith("createSession"):
            return httpx.Response(200, json={"accessJwt": "jwt", "did": "did:plc:1", "handle": "c.bsky.social"})
        if request.url.host == "wp.clubn.online":
            return httpx.Response(200, content=b"jpg", headers={"content-type": "image/jpeg"})
        if p.endswith("uploadBlob"):
            return httpx.Response(200, json={"blob": {"ref": "b"}})
        if p.endswith("createRecord"):
            return httpx.Response(200, json={"uri": "at://did:plc:1/app.bsky.feed.post/9"})
        if p.endswith("/photos"):
            return httpx.Response(200, json={"id": "ph1", "post_id": "1_2"})
        return httpx.Response(404)

    s = Settings(dry_run=False, bluesky_handle="c.bsky.social", bluesky_password="pw", facebook_page_id="1",
                 meta_token="t")
    r, rec = router(s, h)
    post = Post("Torneo", "s", None, "https://wp.clubn.online/c.jpg")
    assert run(r.publish("bluesky", "Torneo #ClubÑ", post)).ok
    record = json.loads(next(q for q in rec.requests if q.url.path.endswith("createRecord")).content)["record"]
    assert record["embed"]["$type"] == "app.bsky.embed.images"
    fb = run(r.publish("facebook", "Torneo", post))
    assert fb.ok and fb.url == "https://www.facebook.com/1_2"


def test_x_direct_signs_with_oauth1_and_posts_text():
    seen = {}

    def h(request):
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"data": {"id": "190", "text": "x"}})

    s = Settings(dry_run=False, x_api_key="ck", x_api_secret="cs", x_access_token="at", x_access_secret="as")
    r, _ = router(s, h)
    assert run(r.route("x")) == "direct"
    res = run(r.publish("x", "Torneo #ClubÑ", POST))
    assert res.ok and res.url == "https://x.com/i/web/status/190"
    assert seen["body"] == {"text": "Torneo #ClubÑ\n\nhttps://wp.clubn.online/flor/"}
    assert seen["auth"].startswith("OAuth ") and 'oauth_consumer_key="ck"' in seen["auth"] and "cs" not in seen["auth"]


def test_x_oauth1_signature_is_correct():
    # Expected value computed independently with oauthlib for the same keys, nonce and timestamp.
    s = Settings(x_api_key="ck", x_api_secret="cs", x_access_token="at", x_access_secret="as")
    header = Router(s, http=httpx.AsyncClient()).x_auth("POST", "https://api.x.com/2/tweets",
                                                       nonce="abc123", timestamp="1700000000")
    assert 'oauth_signature="1Qbah5xUWfIKDIUrAKmyzH2DCK0%3D"' in header


def test_tiktok_is_manual_until_linked_then_posts_a_photo_to_the_inbox():
    calls = []

    def h(request):
        calls.append(request)
        if request.url.path.endswith("/oauth/token/"):
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            assert form["client_secret"] == "cs"
            return httpx.Response(200, json={"access_token": "act", "expires_in": 86400,
                                             "refresh_token": "rft-" + form["grant_type"], "refresh_expires_in": 9})
        if request.url.path.endswith("/post/publish/content/init/"):
            assert request.headers["Authorization"] == "Bearer act"
            return httpx.Response(200, json={"data": {"publish_id": "p_1"}, "error": {"code": "ok", "message": ""}})
        return httpx.Response(404)

    s = Settings(dry_run=False, tiktok_client_key="ck", tiktok_client_secret="cs")
    r, _ = router(s, h)
    assert run(r.route("tiktok")) == "manual"
    assert "client_key=ck" in r.tiktok_auth_url("st") and "video.publish" in r.tiktok_auth_url("st")
    run(r.tiktok_link("the-code"))
    assert r.tiktok_refresh_token() == "rft-authorization_code" and run(r.route("tiktok")) == "direct"
    res = run(r.publish("tiktok", "Torneo #ClubÑ", POST))
    assert res.ok and res.remote_id == "p_1" and "bandeja" in res.detail
    body = json.loads(calls[-1].content)
    assert body["post_mode"] == "MEDIA_UPLOAD" and body["media_type"] == "PHOTO"
    assert body["source_info"]["photo_images"] == [POST.image_url] and "privacy_level" not in body["post_info"]


def test_tiktok_direct_post_uses_the_privacy_setting_and_reports_errors():
    def h(request):
        if request.url.path.endswith("/oauth/token/"):
            return httpx.Response(200, json={"access_token": "act", "refresh_token": "r2", "expires_in": 9000})
        return httpx.Response(403, json={"error": {"code": "unaudited_client_can_only_post_to_private_accounts",
                                                   "message": "x"}})

    s = Settings(dry_run=False, tiktok_client_key="ck", tiktok_client_secret="cs", tiktok_refresh_token="amp-r",
                 tiktok_method="DIRECT_POST", tiktok_privacy="PUBLIC_TO_EVERYONE")
    r, rec = router(s, h)
    res = run(r.publish("tiktok", "hola", POST))
    assert not res.ok and "unaudited" in res.detail
    body = json.loads(rec.requests[-1].content)
    assert body["post_mode"] == "DIRECT_POST" and body["post_info"]["privacy_level"] == "PUBLIC_TO_EVERYONE"
    assert r.tiktok_refresh_token() == "r2"  # the rotated token wins over the one pasted in AMP


# ---------- setup guides for a person ----------

def test_guides_only_for_problems_a_person_must_fix():
    from clubn_bot.social_help import needs_human
    assert needs_human({"ok": False, "route": "manual", "detail": "sin conexión: publicad este texto a mano"})
    assert needs_human({"ok": False, "route": "direct",
                        "detail": "Facebook: HTTP 400: Error validating access token: Session has expired"})
    assert needs_human({"ok": False, "route": "direct", "detail": "Bluesky: HTTP 401: Invalid identifier or password"})
    assert not needs_human({"ok": False, "route": "direct", "detail": "el texto supera el límite de 280 caracteres"})
    assert not needs_human({"ok": False, "route": "direct", "detail": "Instagram necesita una imagen y esta publicación no tiene"})
    assert not needs_human({"ok": True, "route": "direct", "detail": "publicado"})


def test_guides_are_numbered_fit_discord_and_meta_is_sent_once():
    from clubn_bot.social_help import GUIDES, guides_for
    msgs = guides_for(["facebook", "instagram", "x", "nope"])
    assert len(msgs) == 2 and "Facebook e Instagram" in msgs[0] and msgs[1].startswith("**🛠️ Cómo arreglar X**")
    for net in GUIDES:
        text = guides_for([net])[0]
        assert len(text) < 2000 and "\n1. " in text and "AMP" in text or net == "tiktok"


# ---------- pictures for Instagram ----------

def _png(w: int, h: int) -> bytes:
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGBA", (w, h), (200, 30, 30, 255)).save(out, "PNG")
    return out.getvalue()


def test_wide_png_banner_is_fitted_to_an_instagram_jpeg():
    import io
    from PIL import Image
    from clubn_bot.social_images import MAX_RATIO, MIN_RATIO, instagram_ready
    for w, h in ((626, 238), (300, 1200), (900, 900)):
        img = Image.open(io.BytesIO(instagram_ready(_png(w, h))))
        assert img.format == "JPEG" and img.width >= 320 and MIN_RATIO - 0.01 <= img.width / img.height <= MAX_RATIO + 0.01


def test_good_jpeg_is_left_alone():
    import io
    from PIL import Image
    from clubn_bot.social_images import instagram_ready
    out = io.BytesIO()
    Image.new("RGB", (1080, 1080)).save(out, "JPEG")
    assert instagram_ready(out.getvalue()) is None and instagram_ready(b"not an image") is None
