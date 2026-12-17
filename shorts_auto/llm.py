"""OpenAI-compatible chat client (OpenCode Console primary, optional fallback).

No SDK dependency: plain HTTP via `requests` against
`<base_url>/chat/completions`. JSON responses are extracted defensively because
free models occasionally wrap JSON in prose or code fences.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import requests

log = logging.getLogger("shorts_auto.llm")


class LLMError(Exception):
    pass


def extract_json(text: str) -> Any:
    """Pull the first JSON object/array out of a model reply."""
    if text is None:
        raise LLMError("empty LLM reply")
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, flags=re.S | re.I)
    candidates = []
    if fence:
        candidates.append(fence.group(1).strip())
    candidates.append(s)
    for cand in candidates:
        try:
            return json.loads(cand)
        except ValueError:
            pass
    # bracket scan
    for opener, closer in (("{", "}"), ("[", "]")):
        start = s.find(opener)
        if start == -1:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(s[start : i + 1])
                    except ValueError:
                        break
    raise LLMError(f"LLM reply is not valid JSON: {s[:200]!r}")


_HARD_LIMIT_MARKERS = (
    "FreeUsageLimitError",
    "Free usage limit reached",
    "balance is empty",
    "insufficient_quota",
)


class LLMClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        fallback_model: str | None = None,
        timeout: int = 180,
        max_retries: int = 2,
        temperature: float = 0.4,
        max_tokens: int = 4000,
        json_mode: bool = False,
        fallback: dict[str, Any] | None = None,
        session: requests.Session | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.fallback_model = fallback_model
        self.timeout = timeout
        self.max_retries = max_retries
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.json_mode = json_mode
        self.fallback = fallback or {}
        self.session = session or requests.Session()
        self.calls: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_config(cls, app_cfg, session: requests.Session | None = None) -> "LLMClient":
        llm = app_cfg.llm
        key_env = llm.get("api_key_env", "OPENCODE_API_KEY")
        api_key = os.environ.get(key_env, "")
        if not api_key:
            raise LLMError(f"LLM API key missing: set environment variable {key_env}")
        fb = None
        fb_cfg = llm.get("fallback") or {}
        fb_key = os.environ.get(str(fb_cfg.get("api_key_env", "GEMINI_API_KEY")), "") if fb_cfg else ""
        if fb_cfg and fb_key:
            fb = {
                "base_url": fb_cfg.get("base_url"),
                "api_key": fb_key,
                "model": fb_cfg.get("model"),
            }
        return cls(
            base_url=str(llm.get("base_url")),
            api_key=api_key,
            model=str(llm.get("model")),
            fallback_model=llm.get("fallback_model"),
            timeout=int(llm.get("timeout_sec", 180)),
            max_retries=int(llm.get("max_retries", 2)),
            temperature=float(llm.get("temperature", 0.4)),
            max_tokens=int(llm.get("max_tokens", 4000)),
            json_mode=bool(llm.get("json_mode", False)),
            fallback=fb,
            session=session,
        )

    # ------------------------------------------------------------------ HTTP
    def _post_once(self, base_url: str, api_key: str, model: str, messages: list[dict], temperature: float, max_tokens: int) -> str:
        url = base_url.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        resp = self.session.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json=payload,
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            body = (resp.text or "")[:400]
            raise LLMError(f"HTTP {resp.status_code} from {url}: {body}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError(f"Non-JSON response from {url}: {(resp.text or '')[:200]!r}") from exc
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected response shape: {str(data)[:300]}") from exc
        if isinstance(content, list):  # some providers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        return str(content or "")

    def chat(self, messages: list[dict[str, str]], temperature: float | None = None, max_tokens: int | None = None) -> str:
        temperature = self.temperature if temperature is None else temperature
        max_tokens = self.max_tokens if max_tokens is None else max_tokens
        attempts: list[tuple[str, str, str]] = [(self.base_url, self.api_key, self.model)]
        if self.fallback_model:
            attempts.append((self.base_url, self.api_key, self.fallback_model))
        if self.fallback.get("base_url") and self.fallback.get("api_key") and self.fallback.get("model"):
            attempts.append((self.fallback["base_url"], self.fallback["api_key"], self.fallback["model"]))
        last_err: Exception | None = None
        for base_url, api_key, model in attempts:
            for try_no in range(self.max_retries + 1):
                t0 = time.time()
                try:
                    text = self._post_once(base_url, api_key, model, messages, temperature, max_tokens)
                    self.calls.append({"model": model, "ok": True, "sec": round(time.time() - t0, 2)})
                    return text
                except (requests.RequestException, LLMError) as exc:
                    last_err = exc
                    if isinstance(exc, requests.RequestException):
                        retryable = True
                    elif isinstance(exc, LLMError):
                        msg = str(exc)
                        status = getattr(getattr(exc, "response", None), "status_code", None)
                        transient = (status is not None and (status == 429 or status >= 500)) or "HTTP 429" in msg or "HTTP 5" in msg
                        retryable = bool(transient)
                        # HTTP 4xx (other than 429): bad model/key/request - try the next model instead.
                        # Account-level limits (daily free quota, empty balance) will not clear
                        # in a few seconds either, so move on to the next model/provider at once.
                        if any(marker in msg for marker in _HARD_LIMIT_MARKERS):
                            retryable = False
                    else:
                        retryable = False
                    self.calls.append({"model": model, "ok": False, "error": str(exc)[:200]})
                    log.warning("LLM call failed (model=%s, try=%s): %s", model, try_no + 1, str(exc)[:200])
                    if not retryable:
                        break
                    if try_no < self.max_retries:
                        time.sleep(min(15, 2 ** try_no * 2))
        raise LLMError(f"All LLM attempts failed: {last_err}")

    def chat_json(
        self,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        repair_attempts: int = 1,
    ) -> Any:
        text = self.chat(messages, temperature=temperature, max_tokens=max_tokens)
        try:
            return extract_json(text)
        except LLMError:
            if repair_attempts <= 0:
                raise
            repair = messages + [
                {"role": "assistant", "content": text[:4000]},
                {"role": "user", "content": "Your previous reply was not valid JSON. Reply again with ONLY the JSON, no prose or code fences."},
            ]
            text2 = self.chat(repair, temperature=0.0, max_tokens=max_tokens)
            return extract_json(text2)
