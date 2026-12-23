# ADR-010: Vectors in Postgres (pgvector), Qdrant removed

**Status**: Accepted  
**Date**: 2026-12  
**Supersedes**: [ADR-002](002-dual-write-postgres-qdrant.md)

---

## Context

ADR-002 wrote every embedding twice: to `events.embedding` (with an HNSW index, kept for portability) and to a Qdrant collection that answered every search. Three things changed:

- **Erasure.** A GDPR erasure must remove the content and leave verifiable evidence (tombstones and receipts, ADR-009). With two stores, the vector was deleted in a separate call: `forget` had to refuse to run while Qdrant was down, and agent deletion purged Qdrant after the commit, best effort. One store makes erasure a single transaction.
- **Filtered search.** Every search filters by tenant, and often by agent. We measured both engines on 200,000 real OpenAI embeddings (1536 dims), the same 1,000 queries and four filters (25%, 1.5%, 1% and 0.2% of rows):

  | Engine | Recall@10 | Median latency |
  |---|---|---|
  | Qdrant 1.15 as configured (no payload indexes) | 0.64 to 1.0 | 18 to 400 ms |
  | Qdrant 1.15 with payload indexes | 0.97 to 1.0 | 2 to 4 ms |
  | pgvector 0.8, iterative scan | 1.0 | 1 to 10 ms for agent-scoped searches, about 150 ms for a whole large tenant |

  pgvector with iterative scan was exact on every filter, and Postgres answers narrow filters by sorting the matching rows exactly. Tuned Qdrant was faster, especially across a whole large tenant.
- **First install.** Embeddings are off by default on self-host, so Qdrant ran unused for most new users, and it was 77.5 MB of the 440 MB quickstart download.

## Decision

Store and search vectors only in Postgres: `events.embedding vector(1536)` with the HNSW index `idx_events_embedding` (`m = 16`, `ef_construction = 64`, cosine).

- `core/services/vector_search.py` runs the query: tenant (and agent) filter, `ORDER BY embedding <=> $1 LIMIT n`.
- With pgvector 0.8 or later it sets `hnsw.iterative_scan = relaxed_order`, so filtered searches return the number of results asked for.
- It sets `plan_cache_mode = force_custom_plan`, so each query is planned for its own tenant and agent rather than a generic plan.
- `VECTOR_EF_SEARCH` (default 40) trades speed for recall.
- Start-up updates the extension when a newer version is installed, ensures the column and index exist, and logs the version. `/health/deep` reports it as `vector_search`.

## Consequences

**Easier:**
- An event and its vector are written, erased, backed up and restored together.
- One fewer service to run, secure, monitor and back up. The single-container image can offer semantic search.
- Search results can never point at a deleted event, and the stores can never diverge.

**Harder:**
- Search load runs on the main database. For heavy search, route it to a read replica.
- At very large volumes (tens of millions of 1536-dim vectors in one database), the HNSW index needs a lot of RAM, and pgvector has no product quantization. The options are `halfvec`, fewer dimensions, embedding only the event types people search, and partitioning by time.
- A search across a whole large tenant with no agent filter is slower than tuned Qdrant.

## Alternatives considered

**Keep Qdrant and add payload indexes**: the fastest search, but erasure still spans two systems, and every install runs a second store.

**A pluggable vector backend**: possible later, for deployments whose search volume outgrows one Postgres. Any backend must take part in erasure.
