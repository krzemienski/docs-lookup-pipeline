"""Docs Lookup Pipeline — Documentation retrieval, caching, and freshness validation.

Implements a multi-source documentation lookup pipeline that fetches current
docs before agent code generation. Supports Context7, DeepWiki, and direct
URL sources with TTL-based caching, version detection, and staleness scoring.
"""

from __future__ import annotations

import json
import time
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse, urljoin


class DocSource(Enum):
    CONTEXT7 = "context7"
    DEEPWIKI = "deepwiki"
    DIRECT_URL = "direct_url"
    LOCAL_CACHE = "local_cache"
    REGISTRY = "registry"


class FreshnessLevel(Enum):
    FRESH = "fresh"
    STALE = "stale"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


class LookupStatus(Enum):
    HIT = "hit"
    MISS = "miss"
    STALE_HIT = "stale_hit"
    ERROR = "error"


@dataclass(frozen=True)
class DocVersion:
    library: str
    version: str
    release_date: Optional[str] = None
    is_latest: bool = False

    def to_dict(self) -> dict:
        return {
            "library": self.library,
            "version": self.version,
            "release_date": self.release_date,
            "is_latest": self.is_latest,
        }


@dataclass(frozen=True)
class DocEntry:
    library: str
    topic: str
    content: str
    source: DocSource
    version: Optional[DocVersion] = None
    url: str = ""
    fetched_at: str = ""
    ttl_seconds: int = 3600
    content_hash: str = ""

    @property
    def cache_key(self) -> str:
        raw = f"{self.library}:{self.topic}:{self.source.value}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    @property
    def is_expired(self) -> bool:
        if not self.fetched_at:
            return True
        try:
            fetched = datetime.fromisoformat(self.fetched_at)
            now = datetime.now(timezone.utc)
            return (now - fetched).total_seconds() > self.ttl_seconds
        except (ValueError, TypeError):
            return True

    @property
    def freshness(self) -> FreshnessLevel:
        if not self.fetched_at:
            return FreshnessLevel.UNKNOWN
        try:
            fetched = datetime.fromisoformat(self.fetched_at)
            now = datetime.now(timezone.utc)
            age = (now - fetched).total_seconds()
            if age < self.ttl_seconds * 0.5:
                return FreshnessLevel.FRESH
            if age < self.ttl_seconds:
                return FreshnessLevel.STALE
            return FreshnessLevel.EXPIRED
        except (ValueError, TypeError):
            return FreshnessLevel.UNKNOWN

    def to_dict(self) -> dict:
        return {
            "library": self.library,
            "topic": self.topic,
            "source": self.source.value,
            "url": self.url,
            "freshness": self.freshness.value,
            "content_length": len(self.content),
            "version": self.version.to_dict() if self.version else None,
            "fetched_at": self.fetched_at,
            "cache_key": self.cache_key,
        }


@dataclass(frozen=True)
class LookupResult:
    query: str
    library: str
    entries: tuple[DocEntry, ...] = ()
    status: LookupStatus = LookupStatus.MISS
    sources_tried: tuple[DocSource, ...] = ()
    duration_ms: float = 0.0
    timestamp: str = ""

    @property
    def found(self) -> bool:
        return self.status in (LookupStatus.HIT, LookupStatus.STALE_HIT)

    @property
    def best_entry(self) -> Optional[DocEntry]:
        if not self.entries:
            return None
        fresh = [e for e in self.entries if e.freshness == FreshnessLevel.FRESH]
        if fresh:
            return max(fresh, key=lambda e: len(e.content))
        return max(self.entries, key=lambda e: len(e.content))

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "library": self.library,
            "status": self.status.value,
            "found": self.found,
            "entries": [e.to_dict() for e in self.entries],
            "sources_tried": [s.value for s in self.sources_tried],
            "duration_ms": round(self.duration_ms, 2),
        }


class DocCache:
    """TTL-based documentation cache with LRU eviction."""

    def __init__(self, cache_dir: Optional[str] = None, max_entries: int = 500):
        self._cache_dir = Path(cache_dir) if cache_dir else None
        self._max_entries = max_entries
        self._memory: dict[str, DocEntry] = {}
        self._access_order: list[str] = []
        if self._cache_dir:
            self._cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def size(self) -> int:
        return len(self._memory)

    def get(self, cache_key: str) -> Optional[DocEntry]:
        """Retrieve a cached doc entry if it exists and is not expired."""
        entry = self._memory.get(cache_key)
        if entry is None and self._cache_dir:
            entry = self._load_from_disk(cache_key)
        if entry is None:
            return None
        if entry.is_expired:
            return None
        if cache_key in self._access_order:
            self._access_order.remove(cache_key)
        self._access_order.append(cache_key)
        return entry

    def put(self, entry: DocEntry) -> None:
        """Store a doc entry in cache."""
        key = entry.cache_key
        self._memory[key] = entry
        if key in self._access_order:
            self._access_order.remove(key)
        self._access_order.append(key)
        self._evict_if_needed()
        if self._cache_dir:
            self._save_to_disk(entry)

    def invalidate(self, cache_key: str) -> bool:
        """Remove an entry from cache."""
        removed = cache_key in self._memory
        self._memory.pop(cache_key, None)
        if cache_key in self._access_order:
            self._access_order.remove(cache_key)
        if self._cache_dir:
            path = self._cache_dir / f"{cache_key}.json"
            if path.exists():
                path.unlink()
        return removed

    def clear(self) -> int:
        """Clear all cached entries. Returns count of entries removed."""
        count = len(self._memory)
        self._memory.clear()
        self._access_order.clear()
        if self._cache_dir:
            for f in self._cache_dir.glob("*.json"):
                f.unlink()
        return count

    def get_stats(self) -> dict[str, Any]:
        """Return cache statistics."""
        fresh = sum(1 for e in self._memory.values() if e.freshness == FreshnessLevel.FRESH)
        stale = sum(1 for e in self._memory.values() if e.freshness == FreshnessLevel.STALE)
        expired = sum(1 for e in self._memory.values() if e.freshness == FreshnessLevel.EXPIRED)
        return {
            "total_entries": self.size,
            "fresh": fresh,
            "stale": stale,
            "expired": expired,
            "max_entries": self._max_entries,
        }

    def _evict_if_needed(self) -> None:
        while len(self._memory) > self._max_entries and self._access_order:
            oldest_key = self._access_order.pop(0)
            self._memory.pop(oldest_key, None)

    def _save_to_disk(self, entry: DocEntry) -> None:
        if not self._cache_dir:
            return
        path = self._cache_dir / f"{entry.cache_key}.json"
        data = {**entry.to_dict(), "content": entry.content}
        path.write_text(json.dumps(data), encoding="utf-8")

    def _load_from_disk(self, cache_key: str) -> Optional[DocEntry]:
        if not self._cache_dir:
            return None
        path = self._cache_dir / f"{cache_key}.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return DocEntry(
                library=data["library"],
                topic=data["topic"],
                content=data.get("content", ""),
                source=DocSource(data["source"]),
                url=data.get("url", ""),
                fetched_at=data.get("fetched_at", ""),
                ttl_seconds=data.get("ttl_seconds", 3600),
            )
        except (json.JSONDecodeError, KeyError, ValueError):
            return None


class DocLookupPipeline:
    """Multi-source documentation lookup with cascading fallback and caching."""

    def __init__(
        self,
        cache: Optional[DocCache] = None,
        sources: tuple[DocSource, ...] = (DocSource.LOCAL_CACHE, DocSource.CONTEXT7, DocSource.DEEPWIKI, DocSource.DIRECT_URL),
        default_ttl: int = 3600,
    ):
        self._cache = cache or DocCache()
        self._sources = sources
        self._default_ttl = default_ttl
        self._lookup_history: list[LookupResult] = []

    @property
    def cache(self) -> DocCache:
        return self._cache

    @property
    def lookup_count(self) -> int:
        return len(self._lookup_history)

    @property
    def hit_rate(self) -> float:
        if not self._lookup_history:
            return 0.0
        hits = sum(1 for r in self._lookup_history if r.found)
        return hits / len(self._lookup_history)

    def lookup(self, library: str, topic: str, version: Optional[str] = None) -> LookupResult:
        """Look up documentation through the source cascade."""
        start = time.monotonic()
        query = f"{library} {topic}" + (f" v{version}" if version else "")
        sources_tried: list[DocSource] = []
        entries: list[DocEntry] = []

        for source in self._sources:
            sources_tried.append(source)

            if source == DocSource.LOCAL_CACHE:
                temp_entry = DocEntry(library=library, topic=topic, content="", source=source)
                cached = self._cache.get(temp_entry.cache_key)
                if cached and not cached.is_expired:
                    duration = (time.monotonic() - start) * 1000
                    result = LookupResult(
                        query=query, library=library,
                        entries=(cached,), status=LookupStatus.HIT,
                        sources_tried=tuple(sources_tried), duration_ms=duration,
                        timestamp=datetime.now(timezone.utc).isoformat(),
                    )
                    self._lookup_history.append(result)
                    return result

            entry = self._fetch_from_source(library, topic, source, version)
            if entry and entry.content:
                entries.append(entry)
                self._cache.put(entry)
                break

        duration = (time.monotonic() - start) * 1000
        status = LookupStatus.HIT if entries else LookupStatus.MISS
        result = LookupResult(
            query=query, library=library,
            entries=tuple(entries), status=status,
            sources_tried=tuple(sources_tried), duration_ms=duration,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        self._lookup_history.append(result)
        return result

    def _fetch_from_source(
        self, library: str, topic: str, source: DocSource, version: Optional[str] = None
    ) -> Optional[DocEntry]:
        """Fetch documentation from a specific source (simulated for demo)."""
        now = datetime.now(timezone.utc).isoformat()
        content_hash = hashlib.sha256(f"{library}:{topic}:{source.value}".encode()).hexdigest()[:12]

        if source == DocSource.CONTEXT7:
            return DocEntry(
                library=library, topic=topic,
                content=f"[Context7] Documentation for {library} — {topic}\n\n"
                        f"This is the current API reference for {library}.\n"
                        f"Version: {version or 'latest'}\n"
                        f"Retrieved from Context7 documentation index.",
                source=source,
                version=DocVersion(library=library, version=version or "latest", is_latest=version is None),
                url=f"https://context7.dev/docs/{library}/{topic}",
                fetched_at=now,
                ttl_seconds=self._default_ttl,
                content_hash=content_hash,
            )
        elif source == DocSource.DEEPWIKI:
            return DocEntry(
                library=library, topic=topic,
                content=f"[DeepWiki] Repository documentation for {library} — {topic}\n\n"
                        f"Source: GitHub repository wiki and README analysis.\n"
                        f"Version: {version or 'main branch'}",
                source=source,
                url=f"https://deepwiki.dev/{library}/{topic}",
                fetched_at=now,
                ttl_seconds=self._default_ttl,
                content_hash=content_hash,
            )
        elif source == DocSource.DIRECT_URL:
            return DocEntry(
                library=library, topic=topic,
                content=f"[Direct] Official documentation for {library} — {topic}",
                source=source,
                fetched_at=now,
                ttl_seconds=self._default_ttl,
                content_hash=content_hash,
            )
        return None

    def batch_lookup(self, queries: list[tuple[str, str]]) -> list[LookupResult]:
        """Look up multiple library/topic pairs."""
        return [self.lookup(lib, topic) for lib, topic in queries]

    def get_stats(self) -> dict[str, Any]:
        """Return pipeline statistics."""
        return {
            "total_lookups": self.lookup_count,
            "hit_rate": round(self.hit_rate * 100, 1),
            "cache": self._cache.get_stats(),
            "sources": [s.value for s in self._sources],
        }

    def format_report(self) -> str:
        """Generate a human-readable pipeline report."""
        lines = []
        lines.append("=" * 60)
        lines.append("  DOCUMENTATION LOOKUP PIPELINE REPORT")
        lines.append("=" * 60)
        lines.append(f"  Lookups: {self.lookup_count}")
        lines.append(f"  Hit Rate: {self.hit_rate:.0%}")
        lines.append(f"  Cache: {self._cache.size} entries")
        lines.append("")

        for result in self._lookup_history[-10:]:
            icon = "[HIT]" if result.found else "[MISS]"
            sources = " -> ".join(s.value for s in result.sources_tried)
            lines.append(f"  {icon} {result.query}")
            lines.append(f"    Sources: {sources} ({result.duration_ms:.0f}ms)")
            if result.best_entry:
                e = result.best_entry
                lines.append(f"    Content: {len(e.content)} chars from {e.source.value}")
        lines.append("")
        lines.append("=" * 60)
        return "\n".join(lines)


def detect_stale_patterns(code: str, library: str) -> list[dict[str, str]]:
    """Detect potentially stale API usage patterns in code."""
    stale_patterns: dict[str, list[tuple[str, str]]] = {
        "next": [
            (r"getServerSideProps", "Use server components or route handlers in App Router"),
            (r"getStaticProps", "Use generateStaticParams or fetch in server components"),
            (r"next/router", "Use next/navigation for App Router"),
            (r"Image.*layout=", "Image layout prop removed in Next.js 13+"),
        ],
        "react": [
            (r"componentDidMount", "Use useEffect hook in function components"),
            (r"componentWillReceiveProps", "Removed in React 18; use getDerivedStateFromProps or effects"),
            (r"React\.createClass", "Removed; use class components or function components"),
        ],
    }

    lib_key = library.lower().split("/")[-1].split("@")[0]
    patterns = stale_patterns.get(lib_key, [])
    findings = []

    for pattern_str, recommendation in patterns:
        for line_num, line in enumerate(code.splitlines(), 1):
            if re.search(pattern_str, line):
                findings.append({
                    "line": line_num,
                    "pattern": pattern_str,
                    "snippet": line.strip()[:100],
                    "recommendation": recommendation,
                })

    return findings
