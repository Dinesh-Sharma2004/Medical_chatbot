"""Configured OpenAI-compatible chat providers and allowlisted models."""

import json
import os
import random
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import httpx
from fastapi import HTTPException
from .http_clients import sync_client

PROVIDERS = {
    "groq": ("GROQ_API_KEYS", "GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
    "nvidia": (
        "NVIDIA_NIM_API_KEY",
        "NVIDIA_NIM_BASE_URL",
        "https://integrate.api.nvidia.com/v1",
    ),
}


@lru_cache(maxsize=1)
def client():
    return sync_client(timeout=httpx.Timeout(90, connect=8))


def settings(provider):
    secret, endpoint, default = PROVIDERS[provider]
    keys = [k.strip() for k in os.getenv(secret, "").split(",") if k.strip()]
    return os.getenv(endpoint, default).rstrip("/"), keys


def catalogue():
    default = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    rows = json.loads(os.getenv("AI_MODEL_CATALOG_JSON") or "null")
    if rows is None:
        rows = [
            {"provider": "groq", "model_id": default, "display_name": "GPT OSS 120B"},
            {"provider": "nvidia", "model_id": "nvidia/nemotron-3.5-lightning-30b-a3b", "display_name": "Nemotron"},
        ]
    return [
        dict(
            provider=r["provider"],
            model_id=r["model_id"],
            display_name=r.get("display_name", r["model_id"]),
            description=r.get("description", ""),
            pricing_status=r.get("pricing_status", "unknown"),
            free_confirmed=r.get("free_confirmed", False),
            context_length=r.get("context_length"),
            supports_streaming=r.get("supports_streaming", True),
            rate_limit_information=r.get("rate_limit_information"),
            availability="configured" if settings(r["provider"])[1] else "missing key",
        )
        for r in rows if r.get("provider") in PROVIDERS and isinstance(r.get("model_id"), str)
    ]


_discovery = {}
_catalogue_lock = threading.Lock()


def list_models():
    rows = catalogue()
    if os.getenv("MODEL_DISCOVERY_ENABLED", "true").lower() != "true":
        return rows

    def discover(provider):
        base, keys = settings(provider)
        now = time.monotonic()
        with _catalogue_lock:
            cached = _discovery.get(provider)
            if cached and cached[0] > now:
                return provider, cached[1]
        try:
            response = client().get(
                base + "/models",
                headers={"Authorization": "Bearer " + keys[0]},
                timeout=5,
            )
            response.raise_for_status()
            models = {
                model["id"]: model
                for model in response.json()["data"]
                if isinstance(model.get("id"), str)
            }
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            models = None
        with _catalogue_lock:
            _discovery[provider] = (now + (300 if models is not None else 30), models)
        return provider, models

    active = {r["provider"] for r in rows if r["availability"] == "configured"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        found = dict(pool.map(discover, active))
    for row in rows:
        live = found.get(row["provider"])
        row["discovery_status"] = (
            "unknown"
            if live is None
            else "listed"
            if row["model_id"] in live
            else "unlisted"
        )
        model = (live or {}).get(row["model_id"], {})
        row["context_length"] = model.get("context_length", row["context_length"])
    return rows


def select(provider=None, model=None):
    provider = provider or os.getenv("DEFAULT_LLM_PROVIDER", "groq")
    options = [r for r in catalogue() if r["provider"] == provider]
    model = (
        model
        or os.getenv("DEFAULT_LLM_MODEL")
        or (options[0]["model_id"] if options else None)
    )
    if not any(r["model_id"] == model for r in options):
        raise HTTPException(400, "Model is outside the configured catalogue")
    if not settings(provider)[1]:
        raise HTTPException(503, "Selected provider has no configured API key")
    return provider, model


def response_token_limit(selection):
    configured = int(os.getenv("LLM_MAX_TOKENS", "1024"))
    if selection == ("nvidia", "nvidia/nemotron-3.5-lightning-30b-a3b"):
        return max(configured, 4096)
    return configured


def request_options(selection):
    options = {"max_tokens": response_token_limit(selection)}
    if selection == ("nvidia", "nvidia/nemotron-3.5-lightning-30b-a3b"):
        options["reasoning_budget"] = 2048
    return options


def completion(selection, prompt, stream=False):
    provider, model = selection
    base, keys = settings(provider)
    body = dict(
        model=model,
        stream=stream,
        messages=[{"role": "user", "content": prompt}],
        temperature=float(os.getenv("LLM_TEMPERATURE", "0.2")),
        **request_options(selection),
    )
    for attempt in range(3):
        emitted = False
        try:
            headers = {"Authorization": "Bearer " + keys[attempt % len(keys)]}
            with client().stream(
                "POST", base + "/chat/completions", json=body, headers=headers
            ) as response:
                response.raise_for_status()
                if not stream:
                    answer = json.loads(response.read())["choices"][0]["message"][
                        "content"
                    ]
                    if not answer or not answer.strip():
                        raise ValueError("Provider returned an empty completion")
                    yield answer
                    return
                finished = False
                for line in response.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        finished = True
                        break
                    event = json.loads(data)
                    if event.get("error"):
                        raise ValueError("Provider reported a streaming error")
                    for choice in event.get("choices", []):
                        content = choice.get("delta", {}).get("content")
                        if content:
                            emitted = True
                            yield content
                        finished |= bool(choice.get("finish_reason"))
                if not finished or not emitted:
                    raise ValueError("Provider stream ended without a complete answer")
                return
        except (httpx.HTTPStatusError, httpx.TransportError) as exc:
            status = (
                exc.response.status_code
                if isinstance(exc, httpx.HTTPStatusError)
                else None
            )
            if (
                emitted
                or attempt == 2
                or (
                    status not in {None, 408, 429, 500, 502, 503, 504}
                    and not (status == 401 and attempt + 1 < len(keys))
                )
            ):
                raise ValueError(
                    f"{provider} request failed ({status or 'network error'})"
                ) from exc
            time.sleep(0.25 * 2**attempt + random.random() * 0.1)
