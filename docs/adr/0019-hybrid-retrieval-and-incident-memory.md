# ADR-0019: Hybrid retrieval over runbooks and past incidents

- **Status:** accepted
- **Date:** 2026-12-17
- **Story:** IP-18 (Hybrid retrieval and incident memory)

## Context
Two things help an investigation start in the right place: the runbook section that matches
the alert, and incidents like this one that were already solved. Before this story,
`search_runbooks` ranked sections by keyword overlap only, and a resolved run left nothing
behind for the next one. Keyword search misses paraphrases ("RAM keeps climbing" for a memory
runbook); vector search misses exact names (an alert rule, a metric). The story asks for both,
fused with reciprocal rank fusion (RRF) and then reranked, with Recall@5 and NDCG@5 reported
for each part on a labelled set of 30 queries.

## Decision
- **A standalone package, `incidentpilot.retrieval`.** It holds the model (`Document`,
  `Scored`, `Retrieved`), three ports (`Embedder`, `DocumentIndex`, `Reranker`), RRF, the two
  metrics, BM25 and an in-memory index, and `HybridRetriever`. It imports nothing else from
  `incidentpilot`, so the MCP server (which may not import adapters or the domain) and the
  adapters can both use it.
- **`HybridRetriever.search`** runs vector and keyword search at once, each for the top 20
  candidates (`candidates`), fuses the two rankings with RRF (`k = 60`), fetches the fused top
  20 and reranks them. Every result keeps its rank in each list, so a report can say why it
  was found. `mode` (`vector`, `keyword`, `hybrid`) and `rerank` select the variants the
  evaluation compares. A query with no searchable words returns nothing.
- **Dependency-free defaults behind the ports.** `HashingEmbedder` (256 dimensions) hashes
  words, word pairs and character trigrams into a signed, normalised vector: similar wording
  lands close, so misspellings and word forms meet, but it knows no synonyms.
  `LexicalReranker` stands in for a cross-encoder: it scores each of the top 20 on how many
  query words it covers (weighted by rarity among the candidates), matches in the title,
  matching word pairs and how close together the words are, on a 0 to 1 scale. A real
  embedding model and a cross-encoder need new dependencies (sentence-transformers, about
  1 GB with PyTorch), so they are left as a drop-in behind the same ports.
- **Postgres in a deployment.** Migration `0002` adds the `vector` extension and a `documents`
  table: `embedding vector(256)` with an HNSW index (cosine), and a generated `tsvector`
  (title weighted A, body B) with a GIN index. `PgVectorIndex` orders vector search by `<=>`
  and keyword search by `ts_rank_cd` with length normalisation, ORing the query's words.
  That is BM25-like (term frequency, field weights, length normalisation) but not BM25: it has
  no inverse document frequency. The in-memory index uses true BM25 (`k1 = 1.2`, `b = 0.75`,
  title words counted twice).
- **Incident memory.** When a run ends `succeeded` or `partial` with a root cause, the worker
  turns it into a `PastIncident` (alert, service, summary, root cause, category) and remembers
  it (`IncidentMemory` port, `RetrievalIncidentMemory` adapter). A failure to remember is
  logged and never fails the run. The planner asks for the three most similar incidents above
  a reranker score of 0.25 and adds them to its quoted data as `similar_past_incidents`;
  `planner/v3` says they are hints to confirm, never the answer. The ids shown are kept on
  the plan (`Plan.similar_incidents`).
- **Runbooks.** `search_runbooks` uses hybrid search in memory over the files
  (`INCIDENTPILOT_REPO_RUNBOOK_SEARCH=hybrid`, or `keyword` for the old ranking), rebuilt only
  when a file changes. `python -m incidentpilot index` writes every runbook section and every
  resolved run into Postgres, replacing by id, so it is safe to run again.

## Evaluation
`benchmark/retrieval_queries.yaml` has 30 queries: 10 in a runbook's own words, 10 paraphrases
and 10 about past incidents (`benchmark/past_incidents.yaml`, 12 synthetic incidents built from
the fault catalog). Each lists the relevant documents with a grade (2 the best answer, 1 also
useful). The labels were written before any search was run and were not changed after.
`make eval-retrieval` prints the table and writes `reports/retrieval-eval.json`.

Corpus: 57 documents (45 runbook sections, 12 incidents). Defaults: `HashingEmbedder`,
`LexicalReranker`.

| Retrieval | Recall@5 | NDCG@5 |
| --- | --- | --- |
| vector only | 0.633 | 0.585 |
| keyword only | 0.717 | 0.666 |
| hybrid (RRF) | 0.761 | 0.705 |
| hybrid (RRF + rerank) | 0.728 | 0.663 |

Fusion beats either search alone on both measures. The lexical reranker does not improve on
RRF here: it scores each candidate on word overlap again, which the keyword search already
did, so it mostly reshuffles. It is kept in the pipeline because its 0 to 1 score is what the
incident memory's threshold and the MCP tool's scores need, and because the port is where a
cross-encoder goes; with one, the last row is the number to watch.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| sentence-transformers embedder and cross-encoder | Real semantic match | ~1 GB of new dependencies, a model download, CPU time per query | Not without the owner's go-ahead; the ports are ready for it |
| Groq for embeddings | No local model | Groq serves no embedding model | Not available |
| Weighted sum of the two scores | Simple | Scores on different scales need tuning per corpus | RRF uses ranks only, no tuning |
| A separate vector database | Purpose-built | Another service to run | Postgres is already there; pgvector is enough at this size |
| ParadeDB `pg_search` for real BM25 in Postgres | True BM25 | Another extension to install and pin | `ts_rank_cd` is close enough for tens of documents |

## Consequences
- Postgres for a deployment must have the pgvector extension (for example the
  `pgvector/pgvector:pg16` image); migration `0002` fails without it. Integration tests use
  that image.
- The hashing embedder is the weakest part: paraphrases with no shared words are missed
  (vector only scores lowest). Swapping in a real model changes only `bootstrap.retriever`
  and the column dimension (a new migration).
- `search_runbooks` searches in memory, not in Postgres, because the MCP server may not import
  the adapters; the runbook files are the source of truth and there are only a few dozen
  sections. The `documents` table serves the incident memory and any later consumer.
- Postgres full-text search does not split CamelCase names; the in-memory search does
  (`MemoryGrowth` matches "memory growth"), so the two keyword searches can rank differently.
