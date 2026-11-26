# Axiom AI implementation and benchmark

Axiom AI is a workspace for exploring uploaded sales and tabular data. It preserves the question, analysis plan, calculated evidence, and report together so an analyst can check where a figure came from.

## System at a glance

```mermaid
flowchart LR
    B[Browser] -->|One HTTP origin| A[FastAPI and static pages]
    B -->|Session| C[Clerk]
    A --> P[(PostgreSQL)]
    A --> S[(Object storage)]
    W[Background worker] --> P
    W --> S
    W -->|Private Unix socket| D[Isolated parser and DuckDB]
    W -->|Opt-in planning and commentary| G[Groq]
    P -->|Run events and results| A
```

- **One application server.** FastAPI serves the static Next.js export, application API, and server-sent events on port 3000. The browser uses relative API paths. The worker runs in the background. In Compose, the analytics runner has no external network access and communicates through a volume-mounted Unix socket. [Web build](apps/web/next.config.ts) · [App entry point](apps/api/axiom/api.py) · [Compose configuration](compose.yaml)
- **Durable data.** PostgreSQL stores workspaces, memberships, invitations, immutable dataset versions, profiles, threads, runs, jobs, audit events, and dashboard pins. Local storage keeps artifacts under `.axiom/`. S3 is the production storage option. Original bytes and derived Parquet are checked by SHA-256 before use. [Migrations](apps/api/migrations) · [Storage implementation](apps/api/axiom/storage.py)
- **Work by workspace.** Clerk issues the JWT. Axiom checks its signature, issuer, expiry, and authorized browser origin, then enforces membership and role on each workspace operation. Owners manage members and model consent. Editors can submit analyses and manage data. Viewers can read authorized results. The worker checks access before reading data, reserving provider usage, or publishing. [Authentication](apps/api/axiom/auth.py) · [Clerk verification guide](https://clerk.com/docs/guides/sessions/manual-jwt-verification)
- **Durable execution.** PostgreSQL row locks prevent workers from claiming the same job. A lease and monotonic fence prevent a superseded worker from publishing. The worker appends terminal events in the same transaction that publishes a report. Clients reconnect with `Last-Event-ID` and resume the event stream. [Job implementation](apps/api/axiom/jobs.py) · [Background worker](apps/api/axiom/worker.py) · [PostgreSQL locking clauses](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE)

## From file to figure

1. **Upload.** `POST /v1/workspaces/{wid}/uploads` creates a bounded upload session. The bytes go to `PUT /uploads/{id}/bytes`. Completing the session queues ingestion. The parser accepts UTF-8 CSV and one visible Excel sheet. It profiles headers, nulls, exact duplicate rows, and inferred types. Parsed versions are immutable.
2. **Plan.** A question creates a run against a selected dataset version and its metric mapping. LangGraph coordinates planning, execution, validation, and reporting. Groq can return a strict JSON-schema plan when the owner consents. Axiom checks the proposed operation, available columns, measure types, and identifiable question constraints. Timeouts, rate limits, and invalid output fall back to the deterministic planner.
3. **Calculate.** The worker passes an allowlisted typed plan and a copy of the verified Parquet to the private runner. DuckDB executes parameterized queries. The engine uses the selected period and filter scope, checks bounded output, and reconciles grouped retail sums against an independent ungrouped query.
4. **Publish.** The worker saves the plan, typed evidence, widgets, and findings with one terminal result. The workspace uses the same evidence for charts and exports. Model commentary is attached to known evidence identifiers. Exact monetary text keeps cent precision even above JavaScript's safe integer range.

[Ingestion](apps/api/axiom/ingest.py) · [Typed contracts](apps/api/axiom/contracts.py) · [Analytics](apps/api/axiom/analytics.py) · [Analysis flow](apps/api/axiom/flow.py) · [Workspace UI](apps/web/app/workspace/page.tsx)

### Retail accounting

The built-in retail profile expects one row per order line, USD amounts in integer cents, and an order date. List revenue is units times list price. Discounts are applied per sold unit. Refunds use the discounted unit price. Contribution profit subtracts product cost and return handling from net revenue.

- **Margin** is total contribution profit divided by total net revenue for the selected scope. **Return rate** is returned units divided by sold units. A zero denominator yields an unavailable rate.
- **Profit bridge** works at the intersection of region, category, and channel. It calculates volume and mix, then the change in price, discounts, refunds, product cost, and handling cost per unit at current volume. Segment entries and exits are included separately. Effects reconcile to the profit difference before display rounding.
- **Comparison coverage** requires matching data in both requested periods. A request for a missing period produces a no-data result with no numerical widgets. Regional breakdowns use the requested metric.
- **Interpretation** is accounting attribution. Policy changes and causal explanations require additional evidence.

[Fixture definitions and independent reference](datasets/retail-v1/README.md) · [DuckDB execution](apps/api/axiom/analytics.py)

### Operational boundaries

- Files are capped at 25 MiB, 250,000 nonempty data rows, 100 columns, and 16,384 bytes per cell. The Excel parser also bounds archive expansion and accepts value cells. Upload sessions expire after one hour.
- A workspace can have two active analyses. An analysis queued for two minutes without a claim expires. Worker leases last 45 seconds and are renewed during work. An ingest that exhausts its claims enters a user-visible failed state.
- The runner enforces resource limits and a 60-second subprocess timeout. SQL plans use a limited set of metrics and supported operations. During analysis the runner disables DuckDB external access after loading the staged data.
- The worker keeps provider usage reservations and enforces a per-workspace daily token limit. The provider sees a question, column keys, limited date coverage, and the prior plan where relevant. Commentary receives finding identifiers and topics. Owner consent is required before a call.
- Authorization checks apply to previews, event streams, report evidence, and pins. Workspace deletion tombstones access immediately and schedules removal of its artifacts. The release checklist covers managed backups, S3 lifecycle behavior, TLS, and credential configuration.

[Configuration](apps/api/axiom/config.py) · [Runner](apps/api/axiom/runner.py) · [DuckDB deployment guidance](https://duckdb.org/docs/stable/operations_manual/securing_duckdb/overview) · [Deployment](docs/deployment.md)

## What came from where

- **Product and architecture.** The original requirements came from the Axiom AI project brief. The original software specification records the design and the decisions made before implementation. The deployed profile now bundles the frontend and API in one image and uses Groq for model processing. [Original specification](docs/axiom-software-specification.md) · [Current deployment](docs/deployment.md)
- **Visual direction.** REA inspected the public EdgeChat homepage. The reference informed the dark floating header, warm accents, contrast in headline typography, and use of a cinematic landscape. Axiom's canyon hero was generated for this project. The landing copy, glass layers, pinned header, and scroll behavior are implemented here. [Recorded REA evidence](docs/design-reference.md) · [Hero asset](apps/web/public/canyon.webp) · [Motion](apps/web/app/landing-motion.tsx)
- **Frontend distribution.** The Next.js static export creates the pages and assets. FastAPI serves them alongside the registered API. The Clerk browser SDK handles sign-in, Recharts renders report widgets, and the locked font packages supply DM Sans and Instrument Serif. [Frontend dependencies](apps/web/package.json) · [Next.js static exports](https://nextjs.org/docs/app/guides/static-exports) · [FastAPI frontend serving](https://fastapi.tiangolo.com/tutorial/frontend/)
- **Model orchestration.** LangGraph supplies the execution graph. The planning and commentary schemas are Axiom's, and Groq serves `openai/gpt-oss-20b` under its Structured Outputs interface. Local regression tests inject provider failures and compare reports against authored expectations. [Flow implementation](apps/api/axiom/flow.py) · [LangGraph documentation](https://docs.langchain.com/oss/python/langgraph/overview) · [Groq Structured Outputs](https://console.groq.com/docs/structured-outputs)
- **Dataset and expected answers.** The 4,644 sales rows are synthetic and generated inside this repository. The versioned questions reference an independent SQLite calculation and exact rational profit reconciliation. The benchmark uses those known answers to grade outcomes and evidence. [Sample generator](datasets/retail-v1/generate.py) · [Acceptance cases](datasets/retail-v1/cases.json) · [Independent verifier](datasets/retail-v1/verify.py) · [Reference-based evaluation guidance](https://langfuse.com/academy/datasets)

## Where to make changes

- `apps/web/app/` holds the static landing, sign-in, workspace, and report renderer.
- `apps/api/axiom/` holds auth, API routes, lifecycle, provider coordination, parsing, and query execution.
- `apps/api/migrations/` holds ordered schema changes. The runtime role uses `infra/runtime-grants.sql`.
- `apps/api/tests/` and `apps/web/tests/` hold deterministic and browser regressions.
- `scripts/benchmark.py` orchestrates the isolated release benchmark. `scripts/verify-end-to-end.py` runs the focused retail smoke test against a loopback demo instance.
- Running Axiom exposes its endpoint contract at [OpenAPI documentation](http://127.0.0.1:3000/docs).

## Benchmark method

The benchmark compiles a fresh web export, creates a disposable PostgreSQL cluster and object directory, and sends requests through the actual application and worker. It runs the deterministic oracle and optionally the same ten cases through live Groq. The access and lease tests create synthetic users and workspaces. Each API load stage cycles through authenticated dataset, dashboard, and dashboard-settings reads. Reported p50, p95, and p99 use nearest-rank latency. Queue and ingestion time include polling and asynchronous work.

The functional gates cover exact computed figures, required chart roles, ranked output, cancellation, access checks, lease recovery, and browser interactions. Each selected regression suite must execute tests and pass every case. The live evaluation records which planner produced each accepted plan, then grades the application outcome. The load gate requires all requests to succeed and API p95 below 250 ms. Reproduce with [the benchmark command](README.md#run-the-release-benchmark).

## Release benchmark results

The November 27, 2026 run finished at 02:36:58 IST on a 10-core ARM64 macOS host. It used an isolated PostgreSQL cluster and local filesystem storage.

- **Regression suites.** All 34 backend tests and 6 Chromium tests passed. Browser coverage includes the landing header, access routing, sample analysis, evidence, dashboard persistence, and exact monetary formatting.
- **Retail accuracy.** All 10 fixtures passed in each of the two modes. In the live Groq run, 2 accepted plans came from Groq and 8 came from the deterministic planner. Cases cover profit attribution, margin, monthly trends, regional ranking, returns, nulls, missing periods, ambiguous requests, and causal claims. The profit bridge reconciled to a decrease of exactly $302,307.
- **Authenticated API load.** One client completed 60 reads at 1.42 ms p95. Eight concurrent clients completed 160 at 5.87 ms p95. Thirty-two concurrent clients completed 320 at 36.40 ms p95 and 48.94 ms p99. All 540 requests succeeded.
- **Ingestion and analysis.** An Excel workbook with 1,024 rows was ready in 609 ms and produced its exact total in 700 ms. A CSV with 250,000 rows was ready in 1.65 s and analyzed in 782 ms. Uploading 250,001 rows produced the expected row-limit error.
- **Queue and database recovery.** Eight analyses across four workspaces completed with exact results in 2.57 s. With PostgreSQL offline, readiness and authenticated reads returned HTTP 503. A fresh report succeeded in 1.18 s after PostgreSQL restarted while the worker stayed up.
- **Deployment image.** The read-only image started with production settings and separate migration and runtime roles on an isolated PostgreSQL 17 instance. Application health, public pages, the signed-out API response, and exact retail analysis over the network-disabled runner passed. A separate preview run verified the Clerk sign-in form with the configured test instance.
- **Quality checks.** Python lint, TypeScript checking, and Compose configuration validation passed. The Python and JavaScript production dependency audits reported no known vulnerabilities.

The latency figures describe short loopback bursts. Run the [deployment smoke test](docs/deployment.md) against the target HTTPS ingress, private S3 storage, and production Clerk instance. Measure sustained load in that environment before setting capacity limits.

### Defects fixed during the benchmark

- Analysis now honors explicit periods and ranking metrics, requests clarification for an unavailable comparison source, and falls back when a model plan violates validated question constraints.
- Sparse Excel rows and extensionless staged uploads now work through the private runner. Exact currency values survive browser rendering.
- Concurrent sample requests reuse one dataset version and one ingestion job. An expired queued analysis cannot be claimed, and an ingest that exhausts its attempts enters a visible failed state.
- The worker rechecks permission before reading data or publishing. The API reports database outages as HTTP 503, and the worker resumes queue processing when the database is back.
