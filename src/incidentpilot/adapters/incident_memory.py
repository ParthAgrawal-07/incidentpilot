"""Incident memory on hybrid retrieval (IP-18, ADR-0019).

Resolved incidents are documents of kind ``incident`` in the same index as the runbooks:
Postgres with pgvector in a deployment, memory in local mode and tests.
"""

from __future__ import annotations

import logging

from incidentpilot.domain.memory import PastIncident, alert_query
from incidentpilot.domain.models import Alert
from incidentpilot.retrieval import Document, HybridRetriever

logger = logging.getLogger(__name__)

INCIDENT = "incident"


def incident_document(incident: PastIncident) -> Document:
    """A past incident as a retrieval document."""
    metadata = {
        "alert": incident.alert,
        "service": incident.service,
        "summary": incident.summary,
        "root_cause": incident.root_cause,
        "provenance": incident.provenance,
    }
    if incident.category:
        metadata["category"] = incident.category
    return Document(
        id=incident.id,
        kind=INCIDENT,
        title=f"{incident.alert} on {incident.service}",
        text=incident.search_text(),
        metadata=metadata,
    )


def incident_from_document(document: Document, score: float) -> PastIncident:
    meta = document.metadata
    return PastIncident(
        id=document.id,
        alert=meta["alert"],
        service=meta["service"],
        summary=meta.get("summary", ""),
        root_cause=meta["root_cause"],
        provenance="resolution"
        if meta.get("provenance") == "resolution"
        else ("human" if meta.get("provenance") == "human" else "critic"),
        category=meta.get("category"),
        score=round(score, 3),
    )


class RetrievalIncidentMemory:
    """Remembers incidents in a retriever's index and finds similar ones by hybrid search.

    Results scoring below ``min_score`` (the reranker's 0 to 1 scale) are left out, so an
    alert unlike anything seen before gets no past incidents rather than unrelated ones.
    """

    def __init__(self, retriever: HybridRetriever, *, min_score: float = 0.25) -> None:
        self.retriever = retriever
        self.min_score = min_score

    async def remember(self, incident: PastIncident) -> None:
        await self.retriever.add([incident_document(incident)])
        logger.info("incident memory: remembered %s (%s)", incident.id, incident.root_cause)

    async def similar(self, alert: Alert, limit: int) -> list[PastIncident]:
        found = await self.retriever.search(alert_query(alert), limit, kind=INCIDENT)
        found.sort(
            key=lambda r: r.document.metadata.get("provenance") not in {"human", "resolution"}
        )
        return [
            incident_from_document(r.document, r.score)
            for r in found
            if r.score >= self.min_score
            and {"alert", "service", "root_cause"} <= set(r.document.metadata)
        ]
