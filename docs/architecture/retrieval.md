# Hybrid retrieval and incident memory (IP-18)

Runbook sections and resolved incidents are found by vector search and keyword search together,
fused with reciprocal rank fusion and reranked. Resolved runs are remembered and shown to the
planner. Design: [ADR-0019](../adr/0019-hybrid-retrieval-and-incident-memory.md).

## Class diagram

```mermaid
classDiagram
    class Embedder {
        <<interface>>
        +dimension: int
        +embed(texts) list
    }
    class DocumentIndex {
        <<interface>>
        +upsert(documents, vectors)
        +vector_search(vector, limit, kind) list
        +keyword_search(query, limit, kind) list
        +fetch(ids) dict
    }
    class Reranker {
        <<interface>>
        +score(query, documents) list
    }
    class HybridRetriever {
        +candidates: int
        +rrf_k: int
        +add(documents)
        +search(query, limit, kind, mode, rerank) list
    }
    class HashingEmbedder
    class InMemoryIndex
    class PgVectorIndex
    class LexicalReranker
    class IncidentMemory {
        <<interface>>
        +remember(incident)
        +similar(alert, limit) list
    }
    class RetrievalIncidentMemory {
        +min_score: float
    }
    class HybridRunbookSearch
    class Planner
    class Worker
    class RunService

    Embedder <|.. HashingEmbedder
    DocumentIndex <|.. InMemoryIndex
    DocumentIndex <|.. PgVectorIndex
    Reranker <|.. LexicalReranker
    HybridRetriever o-- Embedder
    HybridRetriever o-- DocumentIndex
    HybridRetriever o-- Reranker
    IncidentMemory <|.. RetrievalIncidentMemory
    RetrievalIncidentMemory o-- HybridRetriever
    HybridRunbookSearch o-- HybridRetriever
    Planner --> IncidentMemory : similar
    Worker --> IncidentMemory : remember
    RunService --> IncidentMemory : remember decided runs
```

## One search

```mermaid
sequenceDiagram
    participant C as Caller
    participant R as HybridRetriever
    participant E as Embedder
    participant I as DocumentIndex
    participant K as Reranker
    C->>R: search(query, limit=5)
    par vector search
        R->>E: embed(query)
        E-->>R: vector
        R->>I: vector_search(vector, 20)
    and keyword search
        R->>I: keyword_search(query, 20)
    end
    I-->>R: two rankings
    R->>R: reciprocal rank fusion (k=60), top 20
    R->>I: fetch(ids)
    R->>K: score(query, top 20)
    K-->>R: scores 0 to 1
    R-->>C: top 5, each with its vector and keyword rank
```

## Incident memory

```mermaid
sequenceDiagram
    participant W as Worker
    participant M as IncidentMemory
    participant P as Planner
    participant L as LLM
    W->>W: run finished (succeeded or partial, root cause found)
    W->>M: remember(past incident)
    Note over W,M: a failure is logged, the run is already saved
    P->>M: similar(new alert, 3)
    M-->>P: incidents scoring at least 0.25
    P->>L: alert, services and similar_past_incidents (quoted data)
    L-->>P: plan
```

## Where the documents live

| Mode | Runbook search (`search_runbooks`) | Incident memory |
| --- | --- | --- |
| Local (no database URL) | in memory, from `runbooks/` | in memory, for the life of the process |
| Postgres | in memory, from `runbooks/` | `documents` table (pgvector + full-text search) |

`python -m incidentpilot index` (or `make index`) writes runbook sections and every resolved
run into the `documents` table.
