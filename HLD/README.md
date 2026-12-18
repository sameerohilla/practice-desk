# Practice Desk high-level design

## Prototype

One FastAPI process serves the app and API. The browser selects a firm and workspace. The server resolves the authenticated session, verifies firm membership and checks the selected client assignment. All original bytes, jobs, previews, indexed passages and chat turns live in the same SQLite database. WAL allows reading an existing index while workers commit new documents. Each workspace's index revision advances in the same transaction that publishes its new passages.

~~~mermaid
flowchart LR
  A["Browser · active firm and client"] --> B["API · opaque cookie session"]
  B --> C{"Firm membership and client assignment"}
  C -->|Allowed upload| D["Store original + queued job atomically"]
  C -->|Allowed question| E["Read Ready passages at workspace revision"]
  C -->|Allowed evidence| F["Serve original, page or export"]
  C -->|Denied| G["404 without resource metadata"]
  D --> Q["Fair claim · one active job per firm"]
  Q --> W["Bounded extraction process"]
  W -->|Text or per-page OCR| H["Transcription + structured evidence"]
  H --> I["Publish clauses + Ready + revision in one transaction"]
  I --> E
  E --> J["Ranked passages · revision-aware cache"]
  J --> A
  F --> A
~~~

## Production assumptions and capacity

Assume 8,000 provisioned accountants across 600 firms, 3,000 daily active accounts, 450 peak concurrent sessions, 18,000 new documents/day and 8 pages/document. Assume 35% of pages need OCR, with 6,300 of those pages arriving in the busiest hour. That is 1.75 OCR pages/second at peak. At a planning target of 4 seconds/page per worker core and 65% utilization, start with about 11 OCR cores and scale after measuring the slow-page mix. Use separate extraction pools for digital and image jobs. Assume 150,000 questions/day and a 20 questions/second peak. Start with four search replicas and load-test against scoped corpus sizes before sizing for production.

At 1.3 MB/document, new originals add roughly 23 GB/day or 0.7 TB per 30 days before replication, versioning, previews and index overhead. Set retention with firms and meter byte-days, OCR seconds and indexing cost at the workspace level. Store compressed previews only for pages that need them and keep passage text in warm storage. Track separate OCR costs for rotated, low-quality and handwritten inputs.

## Scale out by workload

| Area | Production design |
| --- | --- |
| Browser and API | Horizontally scaled stateless API behind HTTPS. Postgres stores transactional memberships, sessions, job state and client revisions. Use request-scoped tenant claims with matching predicates and test tenant isolation in every datastore. |
| Originals and previews | Private object storage partitioned by firm and client. Authorize before generating short-lived signed evidence URLs. Use content addresses scoped to a client, encrypted backups, integrity checks and retention rules. |
| Queue | Durable jobs with an outbox for queue publication, leased claims, heartbeats, fencing tokens and a dead-letter queue. Use staged writes and idempotent effects keyed by document ID and extraction version. |
| Worker allocation | Dedicated digital and OCR pools. Use fair scheduling across firms, per-firm tokens for active OCR pages, page and pixel limits, hard timeouts and a separate limit for expensive rotation or handwriting work. |
| Search | Scale separately from uploads. Partition and filter by firm and client before ranking. Use a Ready generation and a bounded context budget. Evaluate the added value of vector ranking against labeled retrieval cases. |
| Cache | Distributed TTL/LRU cache keyed by firm, client, index revision, document filter and inference version. Check membership before cache access. Publish a revision only after the index is readable. |

## Signals and degradation

Measure queue age p50/p95 and oldest job by stage, firm share of active workers, pages/minute, timeouts, OCR confidence, retry rates, indexing lag and publish rate. Alert when oldest-job age stays above two minutes for five minutes or throughput falls below incoming OCR pages/minute for ten minutes. Alert on p95 query latency above one second for ten minutes and inspect candidate counts, cache hit ratio and database contention. Slice latency and error rate by scope size and input type. Use opaque IDs in logs and omit document text and questions.

When extraction slows, preserve Ready evidence and leave new jobs at a visible stage. Production retries use finite attempts with backoff and jitter. Route repeated failures to a review queue. If an optional answer model becomes unavailable, return verified excerpts with anchors. If search itself is unavailable, return an explicit error and keep document access available. Deploy search and worker changes independently.

SQLite makes the prototype reproducible with one file and consistent publication. Disk and write contention become bottlenecks across hosts. Object storage improves storage economics and Postgres leases support independent workers, at the cost of coordinating durable state across services. Local OCR avoids per-page API charges and external document transfer. Managed OCR may improve difficult pages and adds recurring cost, residency review and dependency latency.
