"""Hybrid retrieval (IP-18, ADR-0019): vector search and keyword search, fused and reranked.

A small library that imports nothing else from IncidentPilot, so the Repo/Runbook MCP server
(which stands alone) and the agents' incident memory can both use it. Postgres with pgvector
implements ``DocumentIndex`` in ``incidentpilot.adapters.postgres``.
"""

from incidentpilot.retrieval.bm25 import BM25
from incidentpilot.retrieval.fusion import reciprocal_rank_fusion
from incidentpilot.retrieval.hashing import HashingEmbedder
from incidentpilot.retrieval.hybrid import HybridRetriever
from incidentpilot.retrieval.memory_index import InMemoryIndex
from incidentpilot.retrieval.metrics import ndcg_at_k, recall_at_k
from incidentpilot.retrieval.model import Document, Mode, Retrieved, Scored
from incidentpilot.retrieval.ports import DocumentIndex, Embedder, Reranker
from incidentpilot.retrieval.rerank import LexicalReranker
from incidentpilot.retrieval.text import terms

__all__ = [
    "BM25",
    "Document",
    "DocumentIndex",
    "Embedder",
    "HashingEmbedder",
    "HybridRetriever",
    "InMemoryIndex",
    "LexicalReranker",
    "Mode",
    "Reranker",
    "Retrieved",
    "Scored",
    "ndcg_at_k",
    "recall_at_k",
    "reciprocal_rank_fusion",
    "terms",
]
