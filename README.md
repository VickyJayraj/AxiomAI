# Axiom AI

Axiom AI turns CSV and Excel files into reports you can audit. Ask a question, follow the live run, then inspect the filters, calculations, and evidence behind the result. Save useful charts to a workspace dashboard.

One HTTP server serves the landing page, Clerk sign-in, workspace, API, and server-sent events. The app uses PostgreSQL for durable jobs and DuckDB for analysis. Groq can propose a structured plan and write short commentary. The numbers come from the dataset.

[Implementation and source notes](Info.md) · [Deployment guide](docs/deployment.md) · [Retail fixture](datasets/retail-v1/README.md)

## Get running

Use Node.js 24, pnpm 11.17, uv, Python 3.13, and the PostgreSQL command-line tools. From the repository root, run:

```sh
./scripts/start.sh
```

Open [Axiom AI](http://127.0.0.1:3000). The command builds the frontend, applies migrations, and starts the web process and its worker. When no database URL is configured, it initializes a loopback PostgreSQL cluster under `.axiom/`. Keep this directory to retain your local data. Stop the app with Ctrl+C. If the script initialized the database, stop it separately with `pg_ctl -D .axiom/dev-postgres stop`.

### Sign-in and model processing

- With Clerk configured, choose **Sign in** in the top-right corner. Set `AXIOM_CLERK_ISSUER`, `AXIOM_CLERK_SECRET_KEY`, and `AXIOM_DEV_AUTH=false` in `apps/api/.env`. Set the publishable key in `apps/web/.env.local` as `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`.
- On a clean checkout with no Clerk configuration, the loopback-only demo profile can open the workspace without credentials. For an API environment file with no Clerk settings, set `AXIOM_DEV_AUTH=true` explicitly to use that profile. The production configuration rejects it.
- Set `AXIOM_GROQ_KEY` on the backend to use Groq. The workspace owner enables processing in **Settings → Groq processing**. The default model is `openai/gpt-oss-20b` on Groq. The app can still run its supported calculations when Groq is unavailable or the workspace declines processing.
- Use `AXIOM_DATABASE_URL` to connect to an existing PostgreSQL database. Treat backend keys as secrets. Only the Clerk publishable key belongs in the web build.

## Try the retail analysis

Choose **Try the retail sample**, then run the prefilled question.

> Compare Q2 2025 with Q1 2025. Analyze overall performance, identify the three biggest negative contributors to profit, visualize trends, and suggest actions.

The shipped sample contains 4,644 synthetic order lines. Q2 revenue rose **5.72%**, while contribution profit fell **28.42%**, or **$302,307**. Use **Evidence** on the report to inspect the underlying results. The benchmark reconciles the application's reported figures against a separate SQLite calculation.

You can also upload your own file, check the profile and preview, then ask for a supported aggregation, trend, group comparison, or correlation. A retail metric mapping connects columns to Axiom's profit and return-rate definitions.

## Run the release benchmark

The November 27, 2026 run passed **34 backend tests, 6 browser tests, and all 10 retail cases** with Groq both disabled and enabled. All 540 authenticated API reads succeeded, with a p95 of **36.40 ms** at 32 concurrent clients. The [benchmark results](Info.md#release-benchmark-results) include the load settings, recovery timings, and Groq plan attribution.

Install Chromium for the browser suite once.

```sh
pnpm --dir apps/web install --frozen-lockfile
pnpm --dir apps/web exec playwright install chromium
uv sync --project apps/api --locked --python 3.13
uv run --project apps/api --locked python scripts/benchmark.py --browser
```

The benchmark builds the app in a scratch directory and starts a disposable PostgreSQL cluster, one loopback app server, a worker, and a private runner socket. It exercises the parser, analytics, authorization, worker recovery, browser flows, and concurrent API load. It writes a JSON report to `.axiom/benchmark.json`. A failed functional gate or an API p95 at or above 250 ms returns a nonzero exit status.

Add `--live-groq` to evaluate the ten synthetic retail questions with a configured Groq key. The report records model plans and deterministic fallbacks separately. Use `--output PATH` to retain multiple runs. For the standalone numeric oracle, run `python3 datasets/retail-v1/verify.py`.

## Deploy

The multi-stage Dockerfile builds one application image exposing port 3000. Compose runs migrations, the app, a background worker, and a network-disabled analytics runner connected over a Unix socket. Production uses managed PostgreSQL, a private S3 bucket, Clerk production credentials, Groq, and HTTPS ingress that forwards to the application.

Use [the deployment guide](docs/deployment.md) for the environment variables, database grants, health check, and release smoke test. GitHub Actions runs the deterministic test suite, browser flows, and reference reconciliation.
