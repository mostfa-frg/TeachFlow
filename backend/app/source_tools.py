"""Read instructor-reviewed public sources, using only public focus topics as queries."""

import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx
from app.updates import public_client

CONFIG = Path(__file__).resolve().parents[2] / "config/suggestion_sources.json"


class TrendingLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.heading = False
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "h2":
            self.heading = True
        path = dict(attrs).get("href") or ""
        if self.heading and tag == "a" and re.fullmatch(r"/[\w.-]+/[\w.-]+", path):
            self.links.append((path[1:], "https://github.com" + path))

    def handle_endtag(self, tag):
        if tag == "h2":
            self.heading = False


async def read_source(client, source, topics):
    tool, url = source["tool"], source["url"]
    params, headers = {}, {}
    if tool == "web_search":
        key = os.getenv("BRAVE_SEARCH_API_KEY")
        if not key or not topics:
            raise ValueError(
                "Save public instructor interests and configure BRAVE_SEARCH_API_KEY."
            )
        if url != "https://api.search.brave.com/res/v1/web/search":
            raise ValueError("Review the configured search endpoint.")
        params, headers = {"q": " OR ".join(topics), "count": 6}, {
            "X-Subscription-Token": key
        }
    async with client.stream(
        "GET", url, params=params, headers=headers, follow_redirects=False
    ) as response:
        response.raise_for_status()
        data = bytearray()
        async for part in response.aiter_bytes(32768):
            data.extend(part)
            if len(data) > 2_000_000:
                raise ValueError("Source exceeded the size limit.")
    if tool == "web_search":
        records = [
            (r["title"], r["url"])
            for r in json.loads(data).get("web", {}).get("results", [])
        ]
    elif tool == "github_trending":
        parser = TrendingLinks()
        parser.feed(data.decode("utf-8"))
        records = parser.links
    else:
        if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
            raise ValueError("Unsupported feed declaration.")
        root = ElementTree.fromstring(data)
        records = []
        for item in root.findall(".//item") + root.findall("{*}entry"):
            link = next(
                (
                    el
                    for el in item.findall("{*}link")
                    if el.get("rel", "alternate") == "alternate"
                ),
                None,
            )
            if link is not None:
                records.append(
                    (item.findtext("{*}title"), link.get("href") or link.text)
                )
    return [
        dict(title=title[:200], url=link)
        for title, link in records
        if title and link and urlparse(link).scheme == "https"
    ][:8]


def search_batches(interests):
    """Fit complete public interests into short queries without dropping later entries."""
    batch = []
    for interest in interests:
        if batch and len(" OR ".join([*batch, interest])) > 400:
            yield batch
            batch = []
        batch.append(interest)
    yield batch


SWITCHABLE = {
    "github_trending": "https://github.com/trending",
    "web_search": "https://api.search.brave.com/res/v1/web/search",
}


def source_defaults():
    configured = json.loads(CONFIG.read_text())
    return {tool: any(s["enabled"] and s["tool"] == tool for s in configured)
            for tool in SWITCHABLE}


async def public_sources(tool, topics, enabled=None):
    sources = [
        s for s in json.loads(CONFIG.read_text()) if s["tool"] == tool
        and (s["enabled"] if enabled is None else enabled and (s["enabled"] or s["url"] == SWITCHABLE.get(tool)))
    ]
    items, warnings = [], []
    if not sources:
        return items, ["No reviewed source is enabled for " + tool + "."]
    async with public_client() as client:
        for source in sources:
            try:
                batches = search_batches(topics) if tool == "web_search" else [topics]
                for batch in batches:
                    items.extend(await read_source(client, source, batch))
            except (httpx.HTTPError, ValueError, ElementTree.ParseError, KeyError):
                warnings.append(
                    "Could not read " + source["name"] + ". Check source configuration."
                )
    return items, warnings
