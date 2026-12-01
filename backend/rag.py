import json
import math
import os
from pathlib import Path
from typing import Any

from openai import OpenAI

from backend.settings import Settings


def list_fact_sheet_sources(folder: Path) -> list[dict[str, str]]:
    if not folder.is_dir():
        raise RuntimeError(f"Fact-sheet folder does not exist: {folder}")
    sources: list[dict[str, str]] = []
    for path in sorted(folder.glob("*.txt")):
        text = path.read_text(encoding="utf-8").strip()
        if text:
            sources.append(
                {
                    "title": HealthKnowledgeBase._header(text, "Title")
                    or path.stem.replace("_", " ").title(),
                    "source": HealthKnowledgeBase._header(text, "Source")
                    or "Local health fact sheet",
                    "url": HealthKnowledgeBase._header(text, "URL"),
                }
            )
    return sources


class HealthKnowledgeBase:
    """Search local fact sheets using OpenRouter embeddings and a local index."""

    def __init__(self, settings: Settings, openai: OpenAI):
        self.settings = settings
        self.openai = openai
        self.backend = settings.rag_backend.strip().lower()
        if self.backend not in {"local", "chroma"}:
            raise ValueError("RAG_BACKEND must be either 'local' or 'chroma'.")
        self.collection: Any = None
        if self.backend == "chroma":
            try:
                import chromadb

                self.client = chromadb.PersistentClient(
                    path=str(settings.resolved_chroma_path)
                )
                self.collection = self.client.get_or_create_collection(
                    "health_fact_sheets", metadata={"hnsw:space": "cosine"}
                )
            except (ImportError, OSError) as exc:
                raise RuntimeError(
                    "Chroma could not be loaded on this computer. Set RAG_BACKEND=local "
                    "in .env to use the local search index instead."
                ) from exc

    def index_fact_sheets(self) -> int:
        folder = self.settings.resolved_fact_sheets_dir
        if not folder.is_dir():
            raise RuntimeError(f"Fact-sheet folder does not exist: {folder}")

        documents: list[dict[str, Any]] = []
        for path in sorted(folder.glob("*.txt")):
            text = path.read_text(encoding="utf-8").strip()
            if not text:
                continue
            title = self._header(text, "Title") or path.stem.replace("_", " ").title()
            source = self._header(text, "Source") or "Local health fact sheet"
            url = self._header(text, "URL")
            body = text.split("\n\n", maxsplit=1)[-1]
            paragraphs = [part.strip() for part in body.split("\n\n") if part.strip()]
            for index, paragraph in enumerate(paragraphs):
                documents.append(
                    {
                        "id": f"{path.stem}-{index}",
                        "text": paragraph,
                        "title": title,
                        "source": source,
                        "url": url,
                    }
                )

        if not documents:
            raise RuntimeError(f"No non-empty .txt fact sheets found in {folder}")

        if self.backend == "chroma":
            return self._index_chroma(documents)
        return self._index_local(documents)

    def retrieve(self, query: str, limit: int = 4) -> list[dict[str, str]]:
        if self.backend == "chroma":
            self.index_fact_sheets()
            vector = self._embed([query])[0]
            results = self.collection.query(query_embeddings=[vector], n_results=limit)
            documents = (results.get("documents") or [[]])[0]
            metadatas = (results.get("metadatas") or [[]])[0]
            return [
                self._passage(document, metadatas[index] or {})
                for index, document in enumerate(documents)
            ]

        records = self._read_local_index()
        if not self._index_matches_fact_sheets(records):
            self.index_fact_sheets()
            records = self._read_local_index()
        vector = self._embed([query])[0]
        ranked = sorted(
            records,
            key=lambda record: self._cosine_similarity(vector, record["embedding"]),
            reverse=True,
        )
        return [
            self._passage(record["text"], record)
            for record in ranked[:limit]
        ]

    def list_sources(self) -> list[dict[str, str]]:
        return list_fact_sheet_sources(self.settings.resolved_fact_sheets_dir)

    def _index_local(self, documents: list[dict[str, Any]]) -> int:
        current = self._read_local_index()
        if self._same_documents(current, documents):
            return len(documents)

        embeddings = self._embed([document["text"] for document in documents])
        records = [
            {**document, "embedding": embedding}
            for document, embedding in zip(documents, embeddings, strict=True)
        ]
        index_path = self.settings.resolved_local_index_path
        index_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = index_path.with_suffix(index_path.suffix + ".tmp")
        temporary_path.write_text(
            json.dumps(records, ensure_ascii=True), encoding="utf-8"
        )
        os.replace(temporary_path, index_path)
        return len(records)

    def _index_chroma(self, documents: list[dict[str, Any]]) -> int:
        ids = [document["id"] for document in documents]
        old_ids = set(self.collection.get(include=[])["ids"])
        stale_ids = old_ids.difference(ids)
        if stale_ids:
            self.collection.delete(ids=sorted(stale_ids))

        existing = self.collection.get(ids=ids, include=["documents", "metadatas"])
        old_documents = dict(
            zip(existing["ids"], existing.get("documents", []), strict=True)
        )
        old_metadata = dict(
            zip(existing["ids"], existing.get("metadatas", []), strict=True)
        )
        if all(
            old_documents.get(document["id"]) == document["text"]
            and old_metadata.get(document["id"])
            == {
                "title": document["title"],
                "source": document["source"],
                "url": document["url"],
            }
            for document in documents
        ):
            return len(documents)

        embeddings = self._embed([document["text"] for document in documents])
        self.collection.upsert(
            ids=ids,
            documents=[document["text"] for document in documents],
            metadatas=[
                {
                    "title": document["title"],
                    "source": document["source"],
                    "url": document["url"],
                }
                for document in documents
            ],
            embeddings=embeddings,
        )
        return len(documents)

    def _read_local_index(self) -> list[dict[str, Any]]:
        index_path = self.settings.resolved_local_index_path
        if not index_path.exists():
            return []
        try:
            records = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Could not read the local search index at {index_path}. "
                "Remove that index file and restart to rebuild it."
            ) from exc
        if not isinstance(records, list) or any(
            not isinstance(record, dict)
            or not isinstance(record.get("embedding"), list)
            for record in records
        ):
            raise RuntimeError(
                f"The local search index at {index_path} has an invalid format. "
                "Remove that index file and restart to rebuild it."
            )
        return records

    def _index_matches_fact_sheets(self, records: list[dict[str, Any]]) -> bool:
        documents = self._read_fact_sheet_documents()
        if len(records) != len(documents):
            return False
        by_id = {record.get("id"): record for record in records}
        return all(
            (record := by_id.get(document["id"])) is not None
            and record.get("text") == document["text"]
            and record.get("title") == document["title"]
            and record.get("source") == document["source"]
            and record.get("url") == document["url"]
            for document in documents
        )

    def _read_fact_sheet_documents(self) -> list[dict[str, str]]:
        folder = self.settings.resolved_fact_sheets_dir
        if not folder.is_dir():
            raise RuntimeError(f"Fact-sheet folder does not exist: {folder}")
        documents: list[dict[str, str]] = []
        for path in sorted(folder.glob("*.txt")):
            text = path.read_text(encoding="utf-8").strip()
            if not text:
                continue
            title = self._header(text, "Title") or path.stem.replace("_", " ").title()
            source = self._header(text, "Source") or "Local health fact sheet"
            url = self._header(text, "URL")
            body = text.split("\n\n", maxsplit=1)[-1]
            for index, paragraph in enumerate(
                part.strip() for part in body.split("\n\n") if part.strip()
            ):
                documents.append(
                    {
                        "id": f"{path.stem}-{index}",
                        "text": paragraph,
                        "title": title,
                        "source": source,
                        "url": url,
                    }
                )
        return documents

    @staticmethod
    def _same_documents(
        records: list[dict[str, Any]], documents: list[dict[str, Any]]
    ) -> bool:
        existing = {record.get("id"): record for record in records}
        return len(existing) == len(documents) and all(
            (record := existing.get(document["id"])) is not None
            and all(record.get(key) == value for key, value in document.items())
            for document in documents
        )

    def _embed(self, texts: list[str]) -> list[list[float]]:
        response = self.openai.embeddings.create(
            model=self.settings.embedding_model, input=texts
        )
        return [item.embedding for item in response.data]

    @staticmethod
    def _cosine_similarity(left: list[float], right: list[float]) -> float:
        if len(left) != len(right):
            raise RuntimeError("Embedding dimensions do not match in the local index.")
        left_norm = math.sqrt(sum(value * value for value in left))
        right_norm = math.sqrt(sum(value * value for value in right))
        if left_norm == 0 or right_norm == 0:
            return 0
        return sum(a * b for a, b in zip(left, right, strict=True)) / (
            left_norm * right_norm
        )

    @staticmethod
    def _passage(text: str, metadata: dict[str, Any]) -> dict[str, str]:
        return {
            "text": text,
            "title": str(metadata.get("title", "Health fact sheet")),
            "source": str(metadata.get("source", "")),
            "url": str(metadata.get("url", "")),
        }

    @staticmethod
    def _header(text: str, name: str) -> str:
        prefix = f"{name}:"
        for line in text.splitlines():
            if line.startswith(prefix):
                return line[len(prefix) :].strip()
        return ""
