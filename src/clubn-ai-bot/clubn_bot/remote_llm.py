"""DeepSeek first, the local model as fallback, for Fulgencio's own questions and answers.

FallbackLLM has the same interface as llm.LLM (chat, chat_json, ensure_model, aclose), so the pipeline,
the rules check and the output check use it unchanged. Every call tries DeepSeek's API first and falls
back to the local Ollama model when DeepSeek is not configured, fails, times out, or has no credits.
`last_provider()` tells the caller which one produced the reply it just got, so local answers can be
marked in Discord.

A key DeepSeek rejects (401) or an account without balance (402) pauses DeepSeek for PAUSE_S, so the
bot doesn't wait on a request that can't work for every question; any other error falls back for that
one call only.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import time

import httpx

from .llm import LLM, LLMError, LLMTruncated, extract_json, strip_think, validate

log = logging.getLogger("clubn_bot.remote_llm")

PAUSE_S = 3600
_last = contextvars.ContextVar("clubn_last_provider", default=None)

JSON_HINT = ("\n\nReply with ONLY one valid JSON object matching this JSON schema, with no text before or "
             "after it:\n")


class DeepSeekLLM:
    """Minimal client for DeepSeek's OpenAI-compatible chat API (JSON mode for structured replies)."""

    def __init__(self, api_key: str, model: str = "deepseek-chat", base_url: str = "https://api.deepseek.com",
                 timeout_s: float = 60.0):
        self.api_key = api_key
        self.model = model or "deepseek-chat"
        self.base_url = (base_url or "https://api.deepseek.com").rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout_s)

    @classmethod
    def from_env(cls, env: dict | None = None) -> "DeepSeekLLM | None":
        env = os.environ if env is None else env

        def val(k):  # AMP/.env values may carry a trailing " # comment"
            return (env.get(k) or "").split(" #", 1)[0].strip()

        key = val("DEEPSEEK_API_KEY")
        if not key:
            return None
        return cls(key, val("DEEPSEEK_MODEL") or "deepseek-chat", val("DEEPSEEK_BASE_URL") or "https://api.deepseek.com")

    async def aclose(self):
        await self._client.aclose()

    async def chat(self, messages: list[dict], *, schema: dict | None = None, max_tokens: int = 512,
                   temperature: float = 0.1, model: str | None = None) -> str:
        msgs = [dict(m) for m in messages]
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature}
        if schema:
            body["response_format"] = {"type": "json_object"}
            hint = JSON_HINT + json.dumps(schema, ensure_ascii=False)
            if msgs and msgs[0].get("role") == "system":
                msgs[0]["content"] = msgs[0]["content"] + hint
            else:
                msgs.insert(0, {"role": "system", "content": hint.strip()})
        body["messages"] = msgs
        try:
            r = await self._client.post(f"{self.base_url}/chat/completions", json=body,
                                        headers={"Authorization": f"Bearer {self.api_key}"})
        except httpx.HTTPError as e:
            raise LLMError(f"DeepSeek request failed: {type(e).__name__}") from e
        if r.status_code in (401, 402):
            raise DeepSeekUnavailable(f"DeepSeek rejected the request ({r.status_code})")
        if r.status_code >= 400:
            raise LLMError(f"DeepSeek returned HTTP {r.status_code}")
        try:
            choice = r.json()["choices"][0]
        except (ValueError, KeyError, IndexError) as e:
            raise LLMError("DeepSeek returned an unexpected reply") from e
        text = strip_think(choice.get("message", {}).get("content") or "")
        if schema and choice.get("finish_reason") == "length":
            raise LLMTruncated(f"reply hit the {max_tokens}-token limit")
        return text

    async def chat_json(self, messages: list[dict], schema: dict, *, max_tokens: int = 512, **kw) -> dict:
        data = extract_json(await self.chat(messages, schema=schema, max_tokens=max_tokens, **kw))
        validate(data, schema)
        return data


class DeepSeekUnavailable(LLMError):
    """Bad key or no balance: won't fix itself on the next request."""


class FallbackLLM:
    def __init__(self, local: LLM, remote: DeepSeekLLM | None, clock=time.monotonic):
        self.local = local
        self.remote = remote
        self.cfg = local.cfg
        self.clock = clock
        self.paused_until = 0.0

    @property
    def models(self) -> list[str]:
        return self.local.models

    async def ensure_model(self, log_fn=print) -> None:
        await self.local.ensure_model(log_fn)  # the local model is still needed as the fallback

    async def aclose(self):
        await self.local.aclose()
        if self.remote is not None:
            await self.remote.aclose()

    @staticmethod
    def last_provider() -> str | None:
        """'deepseek' or 'local': who produced the reply of the last call made from this task."""
        return _last.get()

    def _remote_ready(self) -> bool:
        return self.remote is not None and self.clock() >= self.paused_until

    async def _call(self, method: str, *args, **kw):
        if self._remote_ready():
            try:
                out = await getattr(self.remote, method)(*args, **kw)
                _last.set("deepseek")
                return out
            except DeepSeekUnavailable as e:
                self.paused_until = self.clock() + PAUSE_S
                log.warning("%s; using the local model for the next %d min", e, PAUSE_S // 60)
            except LLMError as e:
                log.warning("DeepSeek failed (%s); using the local model for this reply", e)
        out = await getattr(self.local, method)(*args, **kw)
        _last.set("local")
        return out

    async def chat(self, messages: list[dict], **kw) -> str:
        return await self._call("chat", messages, **kw)

    async def chat_json(self, messages: list[dict], schema: dict, **kw) -> dict:
        return await self._call("chat_json", messages, schema, **kw)


def build(local: LLM, provider: str = "deepseek", env: dict | None = None):
    """The model client for Fulgencio's pipeline: DeepSeek with local fallback, or local only."""
    if (provider or "deepseek").lower() == "local":
        return local
    remote = DeepSeekLLM.from_env(env)
    if remote is None:
        log.info("No DeepSeek API key configured: Fulgencio answers with the local model only")
        return local
    log.info("Fulgencio answers with DeepSeek (%s); the local model is the fallback", remote.model)
    return FallbackLLM(local, remote)
