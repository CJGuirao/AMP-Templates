"""Fulgencio answers with DeepSeek first and the local model as fallback; local answers are marked."""
import asyncio
import json

import httpx
import pytest

from clubn_bot import remote_llm
from clubn_bot.answer import LOCAL_MARK, answer_question
from clubn_bot.config import load_config
from clubn_bot.llm import LLM, LLMError
from clubn_bot.remote_llm import DeepSeekLLM, DeepSeekUnavailable, FallbackLLM
from clubn_bot.retrieval import Source

SRC = [Source("Normas", "local:normas.md", "No se permite spam.", "local")]
GENERAL = {"answerable": True, "basis": "general", "answer": "Usa OBS con NVENC.", "sources_used": []}


class Fake:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0
        self.cfg = load_config({}).llm
        self.models = ["local-model"]

    async def chat(self, messages, **kw):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def chat_json(self, messages, schema, **kw):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def aclose(self):
        pass


def run(c):
    return asyncio.run(c)


def test_deepseek_answer_is_not_marked():
    llm = FallbackLLM(Fake(), Fake(GENERAL))
    a = run(answer_question(llm, "¿Qué codificador uso en OBS?", [], mode="relaxed"))
    assert a.ok and LOCAL_MARK not in a.text and llm.local.calls == 0


def test_falls_back_to_local_and_marks_the_answer():
    llm = FallbackLLM(Fake(GENERAL), Fake(LLMError("timeout")))
    a = run(answer_question(llm, "¿Qué codificador uso en OBS?", [], mode="relaxed"))
    assert a.ok and a.text.endswith(LOCAL_MARK) and llm.local.calls == 1
    assert len(a.text) <= 1600  # still fits the room left for the Discord header


def test_no_credits_pauses_deepseek():
    now = [0.0]
    local = Fake("ok", "ok", "ok")
    remote = Fake(DeepSeekUnavailable("DeepSeek rejected the request (402)"), "never used")
    llm = FallbackLLM(local, remote, clock=lambda: now[0])

    async def ask():  # the provider is per task, so read it in the same task as the call
        return await llm.chat([]), llm.last_provider()

    assert run(ask()) == ("ok", "local")
    assert run(ask()) == ("ok", "local") and remote.calls == 1  # paused: not asked again
    now[0] += remote_llm.PAUSE_S + 1
    assert run(ask()) == ("never used", "deepseek")


def test_plain_local_client_marks_every_answer(tmp_path):
    local = LLM(load_config({}).llm)

    async def fake_chat_json(*a, **k):
        return GENERAL

    local.chat_json = fake_chat_json
    a = run(answer_question(local, "¿Qué codificador uso en OBS?", [], mode="relaxed"))
    assert a.text.endswith(LOCAL_MARK)
    run(local.aclose())


def test_not_answerable_gets_no_mark():
    llm = FallbackLLM(Fake({"answerable": False, "answer": "", "sources_used": []}), Fake(LLMError("down")))
    a = run(answer_question(llm, "¿Quién organiza el próximo evento?", SRC, mode="relaxed"))
    assert not a.ok and LOCAL_MARK not in a.text


def test_build_uses_deepseek_only_with_a_key():
    local = Fake()
    assert remote_llm.build(local, "deepseek", env={}) is local
    assert remote_llm.build(local, "local", env={"DEEPSEEK_API_KEY": "k"}) is local
    fb = remote_llm.build(local, "deepseek", env={"DEEPSEEK_API_KEY": "k  # comment", "DEEPSEEK_MODEL": ""})
    assert isinstance(fb, FallbackLLM) and fb.remote.api_key == "k" and fb.remote.model == "deepseek-chat"
    run(fb.remote.aclose())


def test_deepseek_client_json_mode_and_errors():
    seen = {}

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        seen.update(body=body, auth=request.headers["authorization"])
        if body["max_tokens"] == 1:
            return httpx.Response(402, json={"error": "Insufficient Balance"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"answerable": true}'},
                                                       "finish_reason": "stop"}]})

    ds = DeepSeekLLM("secret", base_url="https://api.example.test")
    ds._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    schema = {"type": "object", "properties": {"answerable": {"type": "boolean"}}, "required": ["answerable"]}
    out = run(ds.chat_json([{"role": "system", "content": "S"}, {"role": "user", "content": "Q"}], schema))
    assert out == {"answerable": True}
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert "JSON schema" in seen["body"]["messages"][0]["content"] and seen["auth"] == "Bearer secret"
    with pytest.raises(DeepSeekUnavailable):
        run(ds.chat([{"role": "user", "content": "Q"}], max_tokens=1))
    run(ds.aclose())


def test_answer_provider_setting():
    assert load_config({}).llm.answer_provider == "deepseek"
    assert load_config({"CLUBN_ANSWER_PROVIDER": "local"}).llm.answer_provider == "local"
