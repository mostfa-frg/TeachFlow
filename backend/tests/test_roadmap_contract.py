import asyncio

import httpx
import pytest

from app.core.config import Settings
from app.services import BatchOutputError, OpenAICompatibleRoadmapGenerator


@pytest.mark.parametrize(("choice", "reason", "calls"), [
    ({"message": {"content": '{"topics":[]}'}}, "sessions: Field required", 2),
    ({"message": {"content": "{"}}, "malformed JSON", 2),
    ({"message": {"content": None}}, "no proposal text", 2),
    ({"finish_reason": "length", "message": {"content": "{"}}, "output limit", 1),
])
def test_groq_contract_and_repair(monkeypatch, choice, reason, calls):
    requests = []
    for key in ("all_proxy", "https_proxy", "http_proxy", "ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(key, raising=False)

    async def post(self, url, *, headers, json):
        requests.append(json)
        return httpx.Response(200, json={"choices": [choice]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    config = Settings(llm_base_url="https://api.groq.com/openai/v1", llm_model="openai/gpt-oss-20b",
                      llm_api_key="test", llm_api_style="chat_completions")
    with pytest.raises(BatchOutputError, match=reason):
        asyncio.run(OpenAICompatibleRoadmapGenerator(config).generate({}))
    contract = requests[0]["response_format"]["json_schema"]
    assert contract["strict"] is True
    session = contract["schema"]["$defs"]["SessionProposal"]
    assert "title" in session["required"]
    assert set(session["properties"]) == set(session["required"])
    assert session["additionalProperties"] is False
    assert len(requests) == calls
    if calls == 2:
        assert reason in requests[1]["messages"][1]["content"]
