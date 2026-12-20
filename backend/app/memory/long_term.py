"""Long-term memory — ChromaDB vector store for persistent knowledge.

Three collections:
  1. fix_patterns      — successful bug fixes and their patterns
  2. project_conventions — coding style, architecture patterns, naming rules
  3. user_preferences  — explicit user feedback and preferences

Memories are stored as text chunks with metadata and retrieved via
semantic similarity search when starting new tasks.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar

from app.config import account_id, get_settings

logger = logging.getLogger("codesentry.memory.long_term")

# ChromaDB operations are synchronous and can block on first use (e.g. the
# DefaultEmbeddingFunction downloads its ~80MB model). Run them in a thread
# with a hard timeout so a slow/unreachable network never stalls the pipeline.
MEMORY_CALL_TIMEOUT = 120.0  # seconds
MAX_FALLBACK_MEMORIES = 500
MAX_FALLBACK_CHARS = 16_384
MAX_FALLBACK_METADATA_CHARS = 4096

# Serializes all ChromaDB calls so concurrent tasks don't spawn several
# simultaneous model downloads that compete for bandwidth.
_embedding_lock = threading.Lock()

# ── Data models ────────────────────────────────────────────


@dataclass
class MemoryEntry:
    """A single long-term memory entry."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    collection: str = "fix_patterns"  # fix_patterns | project_conventions | user_preferences
    content: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


# ── ChromaDB client (lazy singleton) ───────────────────────

_client: Any = None


def _get_chroma_client():
    """Return a persistent ChromaDB client, creating it on first call."""
    global _client
    if _client is None:
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        settings = get_settings()
        try:
            # Try connecting to the ChromaDB server
            _client = chromadb.HttpClient(
                host=settings.chroma_host,
                port=settings.chroma_port,
            )
            logger.info("ChromaDB connected at %s:%d", settings.chroma_host, settings.chroma_port)
        except Exception:
            # Fallback to in-memory / persistent local
            persist_dir = os.path.join(os.path.dirname(__file__), "..", "..", "chroma_data")
            os.makedirs(persist_dir, exist_ok=True)
            _client = chromadb.PersistentClient(
                path=persist_dir,
                settings=ChromaSettings(anonymized_telemetry=False),
            )
            logger.info("ChromaDB using persistent local storage at %s", persist_dir)
    return _client


def _get_embedding_fn():
    """Return an embedding function. Uses sentence-transformers as default.

    This is a LOCAL embedding model — no API key required.

    - Disabled entirely when CHROMA_EMBEDDING_ENABLED=false (no ~80MB model
      download; memory degrades to keyword matching).
    - HF_ENDPOINT is forwarded to huggingface_hub so downloads can use a
      mirror (e.g. https://hf-mirror.com) when the default endpoint is slow.
    """
    settings = get_settings()
    if not settings.chroma_embedding_enabled:
        logger.info("ChromaDB embeddings disabled — using keyword fallback memory")
        return None
    if settings.hf_endpoint:
        os.environ.setdefault("HF_ENDPOINT", settings.hf_endpoint)
    try:
        from chromadb.utils import embedding_functions
        return embedding_functions.DefaultEmbeddingFunction()
    except Exception:
        # Ultra-minimal fallback: no embeddings (for tests only)
        logger.warning("DefaultEmbeddingFunction unavailable, using fallback")
        return None


# Collection names
COLLECTIONS = {
    "fix_patterns": "Successful bug fixes, patches, and their resolution patterns",
    "project_conventions": "Project-specific coding conventions, architecture, naming rules",
    "user_preferences": "User feedback, preferences, and explicit instructions",
}


def _partition(name: str) -> str:
    owner = account_id.get()
    return f"cs_{owner}_{name}" if owner else name


class _EmbeddingsDisabled(RuntimeError):
    pass


def _get_or_create_collection(name: str):
    """Get or create a named ChromaDB collection."""
    ef = _get_embedding_fn()
    if ef is None:
        # Offline mode must not even open the user's Chroma database.
        raise _EmbeddingsDisabled
    return _get_chroma_client().get_or_create_collection(
        name=_partition(name), embedding_function=ef, metadata={"description": COLLECTIONS[name]}
    )


_T = TypeVar("_T")


async def _with_collection(name: str, operation: Callable[[Any], _T]) -> _T:
    """Move both synchronous client initialization and collection I/O off the loop."""
    def run() -> _T:
        with _embedding_lock:
            return operation(_get_or_create_collection(name))

    async with asyncio.timeout(MEMORY_CALL_TIMEOUT):
        return await asyncio.to_thread(run)


# ── Public API ─────────────────────────────────────────────


async def store_memory(
    content: str,
    collection: str = "fix_patterns",
    metadata: dict[str, Any] | None = None,
    workspace_root: str | None = None,
) -> str:
    """Store a memory entry in the specified collection.

    Args:
        content: The text content to store.
        collection: One of 'fix_patterns', 'project_conventions', 'user_preferences'.
        metadata: Optional dict with keys like task_type, files, language, etc.
        workspace_root: Project the memory belongs to — memories are retrieved
            per-workspace so one project's experience never leaks into another.

    Returns:
        The memory entry ID.
    """
    if collection not in COLLECTIONS:
        raise ValueError(f"Unknown collection '{collection}'. Choose from: {list(COLLECTIONS)}")

    entry_metadata = dict(metadata or {})
    if workspace_root:
        entry_metadata["workspace"] = workspace_root

    entry = MemoryEntry(
        collection=collection,
        content=content,
        metadata=entry_metadata,
    )

    def _add(col: Any) -> None:
        col.add(
            ids=[entry.id],
            documents=[content],
            metadatas=[{**entry_metadata, "timestamp": entry.timestamp, "collection": collection}],
        )

    try:
        await _with_collection(collection, _add)
        logger.info(
            "MEMORY STORE | collection=%s id=%s content_len=%d",
            collection, entry.id, len(content),
        )
        return entry.id
    except _EmbeddingsDisabled:
        pass
    except Exception as exc:
        logger.warning("ChromaDB write failed, using memory: %s", exc)

    entry.content = entry.content[:MAX_FALLBACK_CHARS]
    if len(str(entry.metadata)) > MAX_FALLBACK_METADATA_CHARS:
        # Retain workspace isolation even when a large file list must be dropped.
        entry.metadata = {"workspace": entry.metadata.get("workspace"), "truncated": True}
    entry.collection = _partition(collection)
    _fallback_memory.append(entry)
    del _fallback_memory[:-MAX_FALLBACK_MEMORIES]
    return entry.id


async def search_memories(
    query: str,
    collection: str = "fix_patterns",
    n_results: int = 5,
    workspace_root: str | None = None,
) -> list[dict[str, Any]]:
    """Search for relevant memories using semantic similarity.

    Args:
        query: The search query text.
        collection: Which collection to search.
        n_results: Max number of results to return.
        workspace_root: When given, only memories stored for this workspace
            are returned (memories from other projects are excluded).

    Returns:
        List of dicts with keys: id, content, metadata, distance.
    """
    if collection not in COLLECTIONS:
        raise ValueError(f"Unknown collection '{collection}'.")

    if n_results < 1:
        return []

    fallback_results = _search_fallback(query, collection, n_results, workspace_root)

    def _query(col: Any) -> Any:
        if not col.count():
            return None
        kwargs: dict[str, Any] = {"query_texts": [query], "n_results": n_results}
        if workspace_root:
            kwargs["where"] = {"workspace": {"$eq": workspace_root}}
        return col.query(**kwargs)

    try:
        results = await _with_collection(collection, _query)
        if results is None:
            return fallback_results
        entries = []
        ids = results.get("ids", [[]])[0]
        docs = results.get("documents", [[]])[0]
        metas = results.get("metadatas", [[]])[0]
        distances = results.get("distances", [[]])[0]

        for i, mem_id in enumerate(ids):
            entries.append({
                "id": mem_id,
                "content": docs[i] if i < len(docs) else "",
                "metadata": metas[i] if i < len(metas) else {},
                "distance": distances[i] if i < len(distances) else None,
            })

        logger.info(
            "MEMORY SEARCH | collection=%s results=%d", collection, len(entries),
        )
        return (entries + fallback_results)[:n_results]

    except _EmbeddingsDisabled:
        return fallback_results
    except Exception as exc:
        logger.warning("ChromaDB search failed, using fallback: %s", exc)
        return fallback_results


async def extract_and_store_insights(
    task: str,
    final_summary: str,
    files_involved: list[str] | None = None,
    workspace_root: str | None = None,
) -> list[str]:
    """Record changes the orchestrator has verified, returning the stored IDs."""
    if not files_involved:
        return []
    ids: list[str] = []
    files = ",".join(files_involved)

    # Store as a fix pattern
    task_lower = task.lower()
    if any(kw in task_lower for kw in ("fix", "bug", "error", "issue", "broken", "修复", "修正")):
        ids.append(await store_memory(
            content=f"Task: {task}\n\nResolution:\n{final_summary[:2000]}",
            collection="fix_patterns",
            metadata={"task_type": "bug_fix", "source": "auto_extracted", "files": files},
            workspace_root=workspace_root,
        ))

    ids.append(await store_memory(
        content=f"Files modified: {', '.join(files_involved)}\nTask: {task}\nSummary: {final_summary[:1000]}",
        collection="project_conventions",
        metadata={"task_type": "code_change", "files": files, "source": "auto_extracted"},
        workspace_root=workspace_root,
    ))

    logger.info("MEMORY EXTRACT | stored %d insights for task", len(ids))
    return ids


async def get_collection_stats() -> dict[str, int]:
    """Return the count of entries in each collection."""
    stats = {}
    for name in COLLECTIONS:
        stats[name] = sum(m.collection == _partition(name) for m in _fallback_memory)
        try:
            stats[name] += await _with_collection(name, lambda col: col.count())
        except _EmbeddingsDisabled:
            pass
        except Exception as exc:
            logger.warning("Unable to count stored memories in %s: %s", name, exc)
    return stats


async def clear_collection(
    collection: str, clear_fallback: bool = False, *, ids: Collection[str] | None = None
) -> int:
    """Delete only the selected IDs, or the whole collection if ids is omitted."""
    if collection not in COLLECTIONS:
        raise ValueError(f"Unknown collection '{collection}'.")
    if ids is not None and not ids:
        return 0

    def _delete(col: Any) -> int:
        selected = col.get(ids=list(ids) if ids is not None else None, include=[])["ids"]
        if selected:
            col.delete(ids=selected)
        return len(selected)

    count = 0
    try:
        count = await _with_collection(collection, _delete)
    except _EmbeddingsDisabled:
        pass
    except Exception as exc:
        logger.warning("Unable to delete memories from %s: %s", collection, exc)

    # Only clear fallback when explicitly requested (avoids cross-test contamination)
    if clear_fallback:
        before = len(_fallback_memory)
        _fallback_memory[:] = [
            m for m in _fallback_memory
            if m.collection != _partition(collection) or (ids is not None and m.id not in ids)
        ]
        count += before - len(_fallback_memory)
    return count


# ── In-memory fallback ─────────────────────────────────────

_fallback_memory: list[MemoryEntry] = []


def _search_fallback(
    query: str,
    collection: str,
    n_results: int,
    workspace_root: str | None = None,
) -> list[dict[str, Any]]:
    """Simple keyword-based fallback search, optionally scoped per workspace."""
    query_lower = query.lower()
    keywords = set(query_lower.split())
    scored = []

    for entry in _fallback_memory:
        if entry.collection != _partition(collection):
            continue
        if workspace_root and entry.metadata.get("workspace") != workspace_root:
            continue
        content_lower = entry.content.lower()
        score = sum(1 for kw in keywords if kw in content_lower)
        if score > 0:
            scored.append((score, entry))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            "id": e.id,
            "content": e.content[:500],
            "metadata": e.metadata,
            "distance": 1.0 / (score + 1),
        }
        for score, e in scored[:n_results]
    ]
