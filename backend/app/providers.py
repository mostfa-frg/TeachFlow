"""Server-side provider selection for live TeachFlow workflows."""
import os
import time
from dataclasses import replace
from itertools import count
from math import ceil

import httpx
from pydantic import ValidationError

from app.core.config import settings
from app.services import InvalidRoadmap, OpenAICompatibleRoadmapGenerator, provider_bad_request


def configured_profiles(primary=settings):
    profiles = {}
    if primary.llm_api_key and primary.llm_model:
        profiles["primary"] = primary
    for name, prefix, url, default_model in (
        ("gemini", "GEMINI", "https://generativelanguage.googleapis.com/v1beta/openai", ""),
        ("openrouter", "OPENROUTER", "https://openrouter.ai/api/v1", "openrouter/free"),
    ):
        key = os.getenv(prefix + "_API_KEY")
        model = os.getenv(prefix + "_MODEL") or default_model
        if key and model:
            profiles[name] = replace(primary, llm_api_key=key, llm_model=model,
                                     llm_base_url=url, llm_api_style="chat_completions")
    return profiles


PROVIDER_ERRORS = (httpx.HTTPError, InvalidRoadmap, ValidationError)


def can_fall_back(error):
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status == 400:
            return provider_bad_request(error.response) != "unknown"
        return status in {401, 408, 413, 429} or status >= 500
    return isinstance(error, (httpx.TransportError, InvalidRoadmap, ValidationError))


class SharedGenerator(OpenAICompatibleRoadmapGenerator):
    """Rotate per completion, so an interrupted roadmap retries only its current batch."""

    def __init__(self, profiles):
        super().__init__(next(iter(profiles.values()), settings))
        self.clients = {key: OpenAICompatibleRoadmapGenerator(cfg) for key, cfg in profiles.items()}
        self.sequence = count()
        self.cooldowns = {}

    async def generate_structured(self, context, schema, instructions):
        if not self.clients:
            return await super().generate_structured(context, schema, instructions)
        names = list(self.clients)
        start = next(self.sequence) % len(names)
        last_error = None
        for name in names[start:] + names[:start]:
            if self.cooldowns.get(name, 0) > time.monotonic():
                continue
            try:
                return await self.clients[name].generate_structured(context, schema, instructions)
            except PROVIDER_ERRORS as exc:
                if not can_fall_back(exc):
                    raise
                if isinstance(exc,httpx.HTTPStatusError) and exc.response.status_code == 429:
                    wait = exc.response.headers.get("Retry-After", "")
                    if wait.isascii() and wait.isdigit() and len(wait) <= 9:
                        self.cooldowns[name] = time.monotonic() + int(wait)
                last_error = exc
        if last_error:
            raise last_error
        remaining = min(self.cooldowns[name] for name in names) - time.monotonic()
        httpx.Response(429, headers={"Retry-After": str(max(1, ceil(remaining)))},
                       request=httpx.Request("POST", "https://providers.invalid")).raise_for_status()
