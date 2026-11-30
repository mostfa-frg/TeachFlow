import asyncio
from unittest.mock import AsyncMock

import httpx

from app.core.config import Settings
from app.providers import SharedGenerator, configured_profiles


def test_pool_rotates_and_skips_cooling_provider(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "second")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("OPENROUTER_API_KEY", "third")
    pool = SharedGenerator(configured_profiles(Settings(llm_api_key="first")))
    response = httpx.Response(429, headers={"Retry-After": "90"},
                              request=httpx.Request("POST", "https://test.invalid"))
    first = pool.clients["primary"].generate_structured = AsyncMock(
        side_effect=httpx.HTTPStatusError("busy", request=response.request, response=response))
    for name in ("gemini", "openrouter"):
        pool.clients[name].generate_structured = AsyncMock(return_value=name)
    async def run():
        return [await pool.generate_structured({"part": i}, dict, "test") for i in range(4)]
    assert asyncio.run(run()) == ["gemini", "gemini", "openrouter", "gemini"]
    first.assert_awaited_once()
    assert pool.clients["gemini"].generate_structured.await_args_list[0].args[0] == {"part": 0}
