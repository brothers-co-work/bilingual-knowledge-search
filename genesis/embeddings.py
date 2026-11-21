"""Local embedding models. No text ever leaves the machine.

* `E5Embedder` — intfloat/multilingual-e5-base (768-d), loaded from the local
  `.models/` cache with `local_files_only=True`, so it cannot reach the network
  at runtime. Download once with `python -m genesis download-model`.
* `HashEmbedder` — deterministic bag-of-terms hashing (768-d). It has no semantic
  ability; tests use it to exercise the SQL/ACL/deletion paths quickly and
  reproducibly without the 1 GB model.
"""
from __future__ import annotations

import hashlib
import math
import os
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import psycopg

from . import textproc

DIMENSION = 768  # must match vector(768) in migrations/0002
REPO = Path(__file__).resolve().parent.parent
MODEL_CACHE = Path(os.environ.get("GENESIS_MODEL_CACHE", REPO / ".models"))
E5_MODEL = "intfloat/multilingual-e5-base"


class Embedder(Protocol):
    model_id: str
    model_version: str

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class HashEmbedder:
    model_id = "test-hash-768"
    model_version = "1"

    def _vec(self, terms: list[str]) -> list[float]:
        v = [0.0] * DIMENSION
        for t in terms:
            h = hashlib.md5(t.encode("utf-8")).digest()
            v[int.from_bytes(h[:4], "big") % DIMENSION] += 1.0 if h[4] & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            latin, hangul = textproc.document_terms(t)
            out.append(self._vec(latin.split() + hangul.split()))
        return out

    def embed_query(self, text: str) -> list[float]:
        latin, hangul = textproc.query_terms(text)
        return self._vec(latin + hangul)


class E5Embedder:
    model_id = E5_MODEL

    def __init__(self, cache_dir: Path = MODEL_CACHE, device: str | None = None):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        from sentence_transformers import SentenceTransformer

        path = local_snapshot(cache_dir)
        self.model_version = path.name[:12]  # HF revision hash of the snapshot
        self._model = SentenceTransformer(str(path), device=device or "cpu", local_files_only=True)
        dim = self._model.get_embedding_dimension() if hasattr(
            self._model, "get_embedding_dimension") else self._model.get_sentence_embedding_dimension()
        if dim != DIMENSION:
            raise ValueError(f"{E5_MODEL} has dimension {dim}, schema expects {DIMENSION}")

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        # e5 models are trained with these prefixes
        vecs = self._model.encode([f"passage: {t}" for t in texts], batch_size=16,
                                  normalize_embeddings=True, show_progress_bar=False)
        return [v.tolist() for v in vecs]

    def embed_query(self, text: str) -> list[float]:
        return self._model.encode([f"query: {text}"], normalize_embeddings=True,
                                  show_progress_bar=False)[0].tolist()


def local_snapshot(cache_dir: Path = MODEL_CACHE) -> Path:
    """Path of the downloaded snapshot (only the files we need are present)."""
    repo = Path(cache_dir) / ("models--" + E5_MODEL.replace("/", "--"))
    ref = repo / "refs" / "main"
    if not ref.is_file():
        raise FileNotFoundError(f"{E5_MODEL} not downloaded; run `python -m genesis download-model`")
    path = repo / "snapshots" / ref.read_text().strip()
    if not (path / "model.safetensors").exists():
        raise FileNotFoundError(f"incomplete model download at {path}")
    return path


def model_available(cache_dir: Path = MODEL_CACHE) -> bool:
    try:
        local_snapshot(cache_dir)
        return True
    except FileNotFoundError:
        return False


@lru_cache(maxsize=1)
def default_embedder() -> E5Embedder:
    return E5Embedder()


def download_model(cache_dir: Path = MODEL_CACHE) -> str:
    """One-time download from the official Hugging Face repository (~1.1 GB)."""
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    from huggingface_hub import snapshot_download
    return snapshot_download(
        E5_MODEL, cache_dir=str(cache_dir),
        allow_patterns=["*.json", "model.safetensors", "sentencepiece.bpe.model",
                        "tokenizer*", "1_Pooling/*"],
    )


def to_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in vec) + "]"


def embed_pending(conn: psycopg.Connection, embedder: Embedder,
                  workspace_id: str | None = None, batch: int = 64) -> int:
    """Embed every current-version, non-deleted chunk that has no row for this model."""
    rows = conn.execute(
        "SELECT c.id, c.workspace_id, c.text, d.title FROM chunks c"
        " JOIN documents d ON d.id = c.document_id AND d.current_version_id = c.version_id"
        "  AND d.deleted_at IS NULL"
        " LEFT JOIN chunk_embeddings e ON e.chunk_id = c.id AND e.model_id = %s"
        " WHERE e.chunk_id IS NULL AND (%s::uuid IS NULL OR c.workspace_id = %s::uuid)"
        " ORDER BY c.id",
        (embedder.model_id, workspace_id, workspace_id),
    ).fetchall()
    conn.commit()
    for i in range(0, len(rows), batch):
        part = rows[i:i + batch]
        vecs = embedder.embed_passages([f"{r['title'] or ''}\n{r['text']}" for r in part])
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO chunk_embeddings (chunk_id, workspace_id, model_id, model_version, embedding)"
                " VALUES (%s, %s, %s, %s, %s::vector) ON CONFLICT DO NOTHING",
                [(r["id"], r["workspace_id"], embedder.model_id, embedder.model_version,
                  to_pgvector(v)) for r, v in zip(part, vecs)],
            )
        conn.commit()
    return len(rows)
