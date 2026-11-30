"""Read-only discovery tools. Only catalog constants may become outbound queries."""
import asyncio
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.models import Material, MaterialChunk, RoadmapVersion, Topic


@dataclass(frozen=True)
class Technology:
    name: str
    registry: str
    repo: str
    topic: str


CATALOG = (
    Technology("fastapi", "pypi", "fastapi/fastapi", "fastapi"),
    Technology("langchain", "pypi", "langchain-ai/langchain", "langchain"),
    Technology("langgraph", "pypi", "langchain-ai/langgraph", "llm"),
    Technology("pydantic", "pypi", "pydantic/pydantic", "pydantic"),
    Technology("pandas", "pypi", "pandas-dev/pandas", "data-analysis"),
    Technology("numpy", "pypi", "numpy/numpy", "numpy"),
    Technology("django", "pypi", "django/django", "django"),
    Technology("torch", "pypi", "pytorch/pytorch", "pytorch"),
    Technology("react", "npm", "facebook/react", "react"),
    Technology("vue", "npm", "vuejs/core", "vue"),
    Technology("typescript", "npm", "microsoft/TypeScript", "typescript"),
    Technology("python", "", "python/cpython", "python"),
)
TOPICS = {"rag": "retrieval-augmented-generation", "ai agents": "ai-agents",
          "llm": "llm", "machine learning": "machine-learning", "sql": "sql"}
ALIASES = {"torch": ("torch", "pytorch")}
LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC",
            "MPL-2.0", "GPL-2.0", "GPL-3.0", "AGPL-3.0", "LGPL-3.0"}
MAX_CONCURRENT_READS = 4


def local_text(db, course_id):
    chunks = select(MaterialChunk.text).join(Material).where(Material.course_id == course_id)
    topics = select(Topic.title).join(RoadmapVersion).where(
        RoadmapVersion.course_id == course_id, RoadmapVersion.state == "approved")
    for query in (chunks, topics):
        yield from db.scalars(query.execution_options(yield_per=100))
    legacy = select(Material.extracted_name).where(
        Material.course_id == course_id, Material.extracted_name.is_not(None), ~Material.chunks.any()
    )
    for name in db.scalars(legacy):
        if Path(name).name != name:
            continue
        try:
            with (settings.data_dir / "materials" / name).open("rb") as source:
                yield source.read(settings.max_upload_bytes).decode("utf-8", errors="replace")
        except OSError:
            continue


def local_targets(db, course_id):
    """Match public vocabulary locally. Never interpolate matched text into a URL."""
    words = {t.name: ALIASES.get(t.name, (t.name,)) for t in CATALOG}
    words.update({key: (key,) for key in TOPICS})
    patterns = {key: re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, terms)) +
                                r")(?![\w-])", re.I) for key, terms in words.items()}
    found = set()
    for value in local_text(db, course_id):
        found.update(k for k, pattern in patterns.items() if k not in found and pattern.search(value))
    packages = [t for t in CATALOG if t.name in found]
    queries = list(dict.fromkeys([TOPICS[k] for k in TOPICS if k in found] + [t.topic for t in packages]))
    return packages, queries


async def fetch(client, url, params=None):
    headers = {"User-Agent": "TeachFlow-course-updates"}
    if url.startswith("https://api.github.com/") and os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    async with client.stream("GET", url, params=params, headers=headers, follow_redirects=False) as response:
        response.raise_for_status()
        body = bytearray()
        async for part in response.aiter_bytes(65536):
            body.extend(part)
            if len(body) > 8_000_000:
                raise ValueError("Source response exceeds 8 MB.")
        if url.endswith(".atom"):
            xml = body.decode("utf-8-sig")
            if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
                raise ValueError("Unexpected feed document type.")
            entry = ET.fromstring(xml).find("{http://www.w3.org/2005/Atom}entry")
            if entry is None:
                raise ValueError("No tags in feed.")
            data = {"tag_name": entry.findtext("{http://www.w3.org/2005/Atom}title")}
        else:
            data = json.loads(body)
        return data, str(response.url), datetime.now(timezone.utc).isoformat()


def findings(kind, name, data, url, date, known_repos):
    def row(title, evidence, key):
        return dict(kind=kind, title=title, evidence=evidence, source_url=url, fetched_at=date, key=key)

    if kind == "scout":
        if not isinstance(data.get("items"), list):
            raise ValueError("Missing repository list.")
        results = []
        for repo in data["items"]:
            license_id = (repo.get("license") or {}).get("spdx_id")
            if license_id not in LICENSES or repo.get("archived") or repo.get("fork"):
                continue
            full_name = repo["full_name"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", full_name) or full_name.lower() in known_repos:
                continue
            tags = set(repo.get("topics", []))
            indicators = ["recognized open-source license"]
            if repo.get("has_wiki"):
                indicators.append("wiki enabled")
            if tags & {"tutorial", "examples", "education", "learning"}:
                indicators.append("education or examples topic")
            results.append(row(full_name, f"GitHub search: {name}. License: {license_id}. "
                               f"Teaching signals {len(indicators)}/3: " + ", ".join(indicators) + ".",
                               full_name))
            results[-1]["source_url"] = "https://github.com/" + full_name
            results[-1]["score"] = len(indicators)
        results.sort(key=lambda result: -result["score"])
        for result in results:
            del result["score"]
        return results[:3]
    if kind == "tracker" and ("api.github.com" in url or url.endswith(".atom")):
        version = data["tag_name"]
        check_version(version)
        notes = data.get("body") or ""
        lines = [line.strip()[:250] for line in notes.splitlines()
                 if re.search(r"deprecat|breaking|backward.incompatib", line, re.I)]
        detail = "Release tag: " + version
        if lines:
            detail += ". Compatibility notes (quoted): " + " | ".join(lines[:3])
    else:
        info = data["info"] if "pypi.org" in url else data
        version = info["version"]
        check_version(version)
        detail = "Registry version: " + version
        if info.get("deprecated"):
            detail += ". Registry deprecation notice: " + str(info["deprecated"])[:400]
        if any("Development Status :: 7 - Inactive" == c for c in info.get("classifiers", [])):
            detail += ". Registry classification: inactive."
    return [row(f"{name} · {version}", detail, version)]


def check_version(version):
    if not isinstance(version, str) or not version.strip() or len(version) > 80:
        raise ValueError("Missing release version.")


async def collect(mode, packages, queries, client, *, focus_search=False):
    jobs = []
    warnings = []
    targets = packages if mode == "tracker" else queries
    known_repos = {target.repo.lower() for target in packages}
    since = (datetime.now(timezone.utc) - timedelta(days=365)).date().isoformat()
    for target in targets:
        if mode == "scout":
            search = target if focus_search else f"topic:{target} created:>={since}"
            jobs.append((target, "https://api.github.com/search/repositories",
                         {"q": f"{search} fork:false archived:false", "sort": "stars", "per_page": 10}))
        else:
            if target.registry:
                registry = (f"https://pypi.org/pypi/{target.name}/json" if target.registry == "pypi"
                            else f"https://registry.npmjs.org/{target.name}/latest")
                jobs.append((target.name, registry, None))
            if target.name == "python":
                jobs.append((target.name, "https://github.com/python/cpython/tags.atom", None))
            else:
                jobs.append((target.name, f"https://api.github.com/repos/{target.repo}/releases/latest", None))

    slots = asyncio.Semaphore(MAX_CONCURRENT_READS)

    async def read(name, url, params):
        try:
            async with slots:
                data, source, date = await asyncio.wait_for(fetch(client, url, params), timeout=10)
            rows = findings(mode, name, data, source, date, known_repos)
            warning = f"{name} (api.github.com): GitHub returned incomplete search results." if mode == "scout" and data.get("incomplete_results") else None
            return rows, warning
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            reason = "rate limit or access restriction" if status in (403, 429) else "source unavailable"
            return [], f"{name} ({httpx.URL(url).host}): HTTP {status}, {reason}."
        except (TimeoutError, httpx.RequestError):
            return [], f"{name} ({httpx.URL(url).host}): source timed out or could not be reached."
        except (TypeError, KeyError, AttributeError, ValueError, ET.ParseError):
            return [], f"{name} ({httpx.URL(url).host}): incomplete, oversized or unreadable response."
    rows = []
    for items, warning in await asyncio.gather(*(read(*job) for job in jobs)):
        rows.extend(items)
        if warning:
            warnings.append(warning)
    return rows, warnings
