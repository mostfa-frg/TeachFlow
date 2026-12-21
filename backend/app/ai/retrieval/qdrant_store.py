"""Qdrant adapter: per-model collections, named dense+sparse vectors and mandatory filters."""

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable

from qdrant_client import QdrantClient, models as qmodels

from app.ai.config import QdrantSettings, get_ai_settings

logger = logging.getLogger("teachflow.ai")

KEYWORD_INDEX_FIELDS = (
    "instructor_id",
    "course_id",
    "document_id",
    "session_id",
    "source_type",
    "content_type",
)


class VectorStoreError(RuntimeError):
    pass


class VectorStoreUnavailableError(VectorStoreError):
    pass


class VectorStoreSchemaError(VectorStoreError):
    pass


@dataclass
class VectorPoint:
    id: str
    dense: list[float]
    sparse_indices: list[int]
    sparse_values: list[float]
    payload: dict[str, Any]


@dataclass
class VectorHit:
    id: str
    score: float
    payload: dict[str, Any]


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", (value or "").lower()).strip("_") or "model"


class QdrantVectorStore:
    """Thin wrapper around QdrantClient with explicit scope filters."""

    def __init__(
        self,
        settings: QdrantSettings | None = None,
        *,
        client: QdrantClient | None = None,
        instructor_id: str | None = None,
    ) -> None:
        self.settings = settings or get_ai_settings().qdrant
        self.instructor_id = (instructor_id or self.settings.instructor_id or "local-instructor").strip()
        self._owns_client = client is None
        if client is not None:
            self.client: QdrantClient | None = client
        elif self.settings.enabled:
            try:
                if self.settings.url:
                    self.client = QdrantClient(
                        url=self.settings.url,
                        api_key=self.settings.api_key,
                        timeout=self.settings.timeout_seconds,
                    )
                else:
                    self.client = QdrantClient(
                        path=self.settings.path,
                        timeout=self.settings.timeout_seconds,
                    )
            except Exception as exc:
                logger.warning("Qdrant client could not be created: %s", exc)
                self.client = None
        else:
            self.client = None

    # -- lifecycle ----------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self.client is not None

    @property
    def dense_name(self) -> str:
        return self.settings.dense_vector

    @property
    def sparse_name(self) -> str:
        return self.settings.sparse_vector

    def close(self) -> None:
        if self._owns_client and self.client is not None:
            try:
                self.client.close()
            except Exception:  # pragma: no cover - defensive
                pass
        self.client = None

    def _require_client(self) -> QdrantClient:
        if self.client is None:
            raise VectorStoreUnavailableError(
                "Qdrant is not configured. Set QDRANT_URL or QDRANT_PATH to enable it."
            )
        return self.client

    def health(self) -> dict[str, Any]:
        mode = "url" if self.settings.url else "path" if self.settings.path else "disabled"
        if self.client is None:
            return {"enabled": False, "mode": mode, "reachable": False, "error": "Qdrant is not configured."}
        try:
            collections = [item.name for item in self.client.get_collections().collections]
            return {
                "enabled": True,
                "mode": mode,
                "reachable": True,
                "collection_base": self.settings.collection,
                "collections": sorted(collections),
                "instructor_id": self.instructor_id,
            }
        except Exception as exc:
            return {"enabled": True, "mode": mode, "reachable": False, "error": str(exc)}

    # -- collections --------------------------------------------------------
    def collection_name(self, model_key: str, dimension: int) -> str:
        base = _slug(self.settings.collection or "teachflow_chunks")
        name = f"{base}_{_slug(model_key)}_{int(dimension)}"
        return name[:120]

    def list_collections(self, prefix: str | None = None) -> list[str]:
        client = self._require_client()
        try:
            names = [item.name for item in client.get_collections().collections]
        except Exception as exc:
            raise VectorStoreUnavailableError(f"Qdrant is unreachable: {exc}") from exc
        if prefix:
            return sorted(name for name in names if name.startswith(prefix))
        return sorted(names)

    def ensure_collection(self, collection_name: str, dimension: int) -> None:
        client = self._require_client()
        try:
            exists = client.collection_exists(collection_name)
        except Exception as exc:
            raise VectorStoreUnavailableError(f"Qdrant is unreachable: {exc}") from exc
        if exists:
            info = client.get_collection(collection_name)
            params = getattr(getattr(info, "config", None), "params", None)
            vectors = getattr(params, "vectors", None)
            dense = None
            if isinstance(vectors, dict):
                dense = vectors.get(self.dense_name)
            else:
                dense = vectors
            if dense is None or getattr(dense, "size", None) != int(dimension):
                raise VectorStoreSchemaError(
                    f"Qdrant collection '{collection_name}' has an incompatible dense vector "
                    f"configuration (expected size {dimension}). Use a new QDRANT_COLLECTION "
                    "or re-index with the matching embedding model."
                )
            sparse_map = getattr(params, "sparse_vectors", None) or {}
            if self.sparse_name not in sparse_map:
                raise VectorStoreSchemaError(
                    f"Qdrant collection '{collection_name}' is missing the named sparse vector "
                    f"'{self.sparse_name}'."
                )
            return
        client.create_collection(
            collection_name=collection_name,
            vectors_config={
                self.dense_name: qmodels.VectorParams(
                    size=int(dimension), distance=qmodels.Distance.COSINE
                )
            },
            sparse_vectors_config={self.sparse_name: qmodels.SparseVectorParams()},
        )
        for field in KEYWORD_INDEX_FIELDS:
            try:
                client.create_payload_index(
                    collection_name=collection_name,
                    field_name=field,
                    field_schema=qmodels.PayloadSchemaType.KEYWORD,
                )
            except Exception as exc:  # pragma: no cover - optional optimization
                logger.debug("Payload index creation skipped (%s): %s", field, exc)

    def drop_collection(self, collection_name: str) -> bool:
        client = self._require_client()
        try:
            if not client.collection_exists(collection_name):
                return False
            client.delete_collection(collection_name)
            return True
        except Exception as exc:
            raise VectorStoreUnavailableError(f"Qdrant delete_collection failed: {exc}") from exc

    # -- filters ------------------------------------------------------------
    def _scope_filter(
        self,
        course_id: str,
        *,
        document_ids: Iterable[str] | None = None,
        source_types: Iterable[str] | None = None,
        session_id: str | None = None,
    ) -> qmodels.Filter:
        must: list[qmodels.Condition] = [
            qmodels.FieldCondition(
                key="instructor_id", match=qmodels.MatchValue(value=self.instructor_id)
            ),
            qmodels.FieldCondition(key="course_id", match=qmodels.MatchValue(value=course_id)),
        ]
        document_list = [value for value in (document_ids or []) if value]
        if document_list:
            must.append(
                qmodels.FieldCondition(key="document_id", match=qmodels.MatchAny(any=document_list))
            )
        type_list = [value for value in (source_types or []) if value]
        if type_list:
            must.append(
                qmodels.FieldCondition(key="source_type", match=qmodels.MatchAny(any=type_list))
            )
        if session_id:
            must.append(
                qmodels.FieldCondition(key="session_id", match=qmodels.MatchValue(value=session_id))
            )
        return qmodels.Filter(must=must)

    # -- writes -------------------------------------------------------------
    def upsert(self, collection_name: str, points: list[VectorPoint]) -> int:
        client = self._require_client()
        if not points:
            return 0
        batch_size = 128
        written = 0
        for start in range(0, len(points), batch_size):
            batch = points[start:start + batch_size]
            structures = [
                qmodels.PointStruct(
                    id=point.id,
                    vector={
                        self.dense_name: point.dense,
                        self.sparse_name: qmodels.SparseVector(
                            indices=point.sparse_indices, values=point.sparse_values
                        ),
                    },
                    payload=point.payload,
                )
                for point in batch
            ]
            try:
                client.upsert(collection_name=collection_name, points=structures, wait=True)
            except Exception as exc:
                raise VectorStoreError(f"Qdrant upsert failed: {exc}") from exc
            written += len(structures)
        return written

    def delete_document(self, course_id: str, document_id: str, collection_name: str | None = None) -> None:
        client = self._require_client()
        scope = self._scope_filter(course_id, document_ids=[document_id])
        names = [collection_name] if collection_name else self.list_collections(
            prefix=f"{_slug(self.settings.collection or 'teachflow_chunks')}_"
        )
        for name in names:
            try:
                if not client.collection_exists(name):
                    continue
                client.delete(
                    collection_name=name,
                    points_selector=qmodels.FilterSelector(filter=scope),
                    wait=True,
                )
            except Exception as exc:
                raise VectorStoreError(f"Qdrant delete failed: {exc}") from exc

    def delete_course(self, course_id: str, collection_name: str | None = None) -> None:
        client = self._require_client()
        scope = self._scope_filter(course_id)
        names = [collection_name] if collection_name else self.list_collections(
            prefix=f"{_slug(self.settings.collection or 'teachflow_chunks')}_"
        )
        for name in names:
            try:
                if not client.collection_exists(name):
                    continue
                client.delete(
                    collection_name=name,
                    points_selector=qmodels.FilterSelector(filter=scope),
                    wait=True,
                )
            except Exception as exc:
                raise VectorStoreError(f"Qdrant delete failed: {exc}") from exc

    # -- reads --------------------------------------------------------------
    def search_dense(
        self,
        collection_name: str,
        vector: list[float],
        course_id: str,
        *,
        limit: int = 30,
        document_ids: Iterable[str] | None = None,
        source_types: Iterable[str] | None = None,
        session_id: str | None = None,
        score_threshold: float | None = None,
    ) -> list[VectorHit]:
        client = self._require_client()
        scope = self._scope_filter(
            course_id, document_ids=document_ids, source_types=source_types, session_id=session_id
        )
        try:
            response = client.query_points(
                collection_name=collection_name,
                query=vector,
                using=self.dense_name,
                query_filter=scope,
                limit=limit,
                with_payload=True,
                with_vectors=False,
                score_threshold=score_threshold,
            )
        except Exception as exc:
            raise VectorStoreError(f"Qdrant dense search failed: {exc}") from exc
        return [
            VectorHit(id=str(point.id), score=float(point.score), payload=dict(point.payload or {}))
            for point in response.points
        ]

    def search_sparse(
        self,
        collection_name: str,
        indices: list[int],
        values: list[float],
        course_id: str,
        *,
        limit: int = 30,
        document_ids: Iterable[str] | None = None,
        source_types: Iterable[str] | None = None,
        session_id: str | None = None,
        score_threshold: float | None = None,
    ) -> list[VectorHit]:
        client = self._require_client()
        if not indices:
            return []
        scope = self._scope_filter(
            course_id, document_ids=document_ids, source_types=source_types, session_id=session_id
        )
        try:
            response = client.query_points(
                collection_name=collection_name,
                query=qmodels.SparseVector(indices=indices, values=values),
                using=self.sparse_name,
                query_filter=scope,
                limit=limit,
                with_payload=True,
                with_vectors=False,
                score_threshold=score_threshold,
            )
        except Exception as exc:
            raise VectorStoreError(f"Qdrant sparse search failed: {exc}") from exc
        return [
            VectorHit(id=str(point.id), score=float(point.score), payload=dict(point.payload or {}))
            for point in response.points
        ]

    def count(self, course_id: str, collection_name: str | None = None) -> int:
        client = self._require_client()
        scope = self._scope_filter(course_id)
        names = [collection_name] if collection_name else self.list_collections(
            prefix=f"{_slug(self.settings.collection or 'teachflow_chunks')}_"
        )
        total = 0
        for name in names:
            try:
                if not client.collection_exists(name):
                    continue
                result = client.count(collection_name=name, count_filter=scope, exact=True)
                total += int(result.count)
            except Exception as exc:
                raise VectorStoreError(f"Qdrant count failed: {exc}") from exc
        return total

    def scroll_chunk_ids(self, course_id: str, collection_name: str) -> set[str]:
        client = self._require_client()
        scope = self._scope_filter(course_id)
        identifiers: set[str] = set()
        offset = None
        try:
            if not client.collection_exists(collection_name):
                return identifiers
            while True:
                points, offset = client.scroll(
                    collection_name=collection_name,
                    scroll_filter=scope,
                    limit=256,
                    offset=offset,
                    with_payload=["chunk_id"],
                    with_vectors=False,
                )
                for point in points:
                    payload = point.payload or {}
                    if payload.get("chunk_id"):
                        identifiers.add(str(payload["chunk_id"]))
                if offset is None:
                    break
        except Exception as exc:
            raise VectorStoreError(f"Qdrant scroll failed: {exc}") from exc
        return identifiers


__all__ = [
    "QdrantVectorStore",
    "VectorHit",
    "VectorPoint",
    "VectorStoreError",
    "VectorStoreSchemaError",
    "VectorStoreUnavailableError",
]
