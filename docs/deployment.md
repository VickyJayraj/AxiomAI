# Deploy Axiom AI

Axiom serves its frontend, API, and live analysis stream from a single HTTP process on port 3000. The Docker image contains the same frontend build and FastAPI application used by `./scripts/start.sh`. Background jobs run in a worker without a network listener. The deployed analytics runner has no external network access and accepts work only through a shared Unix socket.

## Configure the environment

1. Point your public HTTPS ingress at the application's port 3000. Docker Compose binds this port to loopback for an ingress on the same host. For a managed container deployment, route HTTPS ingress directly to port 3000. Preserve the requested host and scheme, allow 25 MiB uploads, and disable buffering for server-sent events. Set `FORWARDED_ALLOW_IPS` to the trusted ingress address as seen by the application when it differs from the default.
2. Create a UTF-8 PostgreSQL database and a private S3 bucket. Use a migration database role that owns the application's schema and a separate runtime role. Run `infra/runtime-grants.sql` as the migration role. Enable encryption, block public access, and restrict the AWS identity to object operations for this bucket. Provide that identity through the AWS SDK credential chain supported by the host. If a provider-specific CA is needed for PostgreSQL, mount and reference it in the database URLs.
3. Configure a production Clerk application for the public HTTPS origin. Set its issuer, secret, and `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` in the application environment. Configure a Groq API key for the backend. The default Groq model is `openai/gpt-oss-20b`.
4. Copy `.env.example` to a protected environment file and populate the required values from your secret manager.

```sh
docker compose --env-file .env config --quiet
docker compose --env-file .env up --build -d
docker compose --env-file .env ps
curl --fail http://127.0.0.1:3000/health/ready
```

The migration must finish before the application and worker can start. The runner starts without cloud credentials or external network access. It processes one bounded input per subprocess. The worker retains the durable PostgreSQL job queue and handles ingestion, analysis, and deletion.

## Vercel

The Vercel configuration serves the same application image as one HTTP service and runs the job worker as a Daemon. The Daemon starts its parser under a separate Unix user with a network syscall filter. The workflow still uses PostgreSQL leases, and the worker connects to the parser over a private Unix socket inside the Daemon.

- The Vercel image includes the isolated parser user by default. The launcher drops privileges before serving HTTP or handling jobs.
- Set `AXIOM_UPLOAD_MIB=4` for the basic Vercel request-body limit. The browser reads the enforced limit from the application at runtime. Higher limits require compatible Vercel compute settings or direct uploads to object storage.
- Apply migrations to a hosted PostgreSQL schema and configure the restricted runtime connection, private object storage, model key, and Clerk environment. For a database that uses a private CA, set `AXIOM_DATABASE_CA_B64` to the provider's base64-encoded PEM and use `sslmode=verify-full sslrootcert=/tmp/axiom-database-ca.pem sslcertmode=disable` in the database connection settings. The worker launcher creates the socket in its container. Set `AXIOM_RUNNER_SOCKET=/tmp/axiom-runner.sock` for the HTTP service's production startup contract.
- Use the database provider's transaction pooler for the Vercel runtime. For Supabase, use its shared endpoint on port `6543` and set `AXIOM_DB_TRANSACTION_POOLER=true`. This disables prepared statements and opens up to two client connections per process on demand. Run schema migrations through a session connection with the migration role. [Supabase PostgreSQL connection modes](https://supabase.com/docs/guides/database/connecting-to-postgres#pooler-transaction-mode)
- For Supabase Storage or another S3-compatible endpoint on Vercel, set `AXIOM_S3_ENDPOINT_URL` and `AXIOM_S3_REGION`. Store `AXIOM_S3_ACCESS_KEY_ID` and `AXIOM_S3_SECRET_ACCESS_KEY` as secrets. Set `AXIOM_S3_SESSION_TOKEN` as a secret when the provider supplies a session token.
- Use Clerk development keys for a temporary authenticated release on a `vercel.app` hostname. Set the exact HTTPS origin in `AXIOM_ALLOWED_ORIGINS`. Use an owned domain and a Clerk production instance when launching with production identity.

Daemons run in the Vercel production environment. On Hobby, one 1 GiB worker can run for up to 420 hours per month, subject to compute quotas. [Vercel Daemon limits](https://vercel.com/docs/daemons/limits) · [Vercel request limits](https://vercel.com/docs/functions/limitations#request-body-size) · [Clerk on Vercel](https://clerk.com/docs/guides/development/deployment/vercel)

## Smoke test and operate

Open your public Axiom URL and sign in. Create a workspace and enable Groq processing in Settings. Run the retail sample, inspect the evidence, and pin a chart. Compare the key results with `datasets/retail-v1/README.md`. Upload a small spreadsheet and test the separate ingestion path. Confirm browser reload restores the pinned chart and history. Test workspace isolation with two signed-in accounts.

Monitor readiness, queue age, worker failures, runner health, and S3 and PostgreSQL errors. Inspect provider budgets in `provider_usage` and failed states in `jobs`. Provider request usage and run progress are recorded independently of the user-facing report.

Configure PostgreSQL point-in-time recovery and S3 version retention with coordinated retention periods. Test restoration in a disposable environment and apply outstanding deletion records before restoring access. Retain previous application images and use compatible migrations during updates. Freeze writes and take a backup before a schema change that cannot run against the previous image.

## Release status

The original specification records the earlier hosting and provider decisions. The current release uses one application origin and Groq for structured plans and commentary. Unavailable provider responses fall back to deterministic planning and computed evidence. Dataset versions and metric mappings are immutable. Dashboard pins preserve the evidence from their original runs.

Production rollout requires valid Clerk, Groq, and S3 credentials and a smoke test on the target HTTPS origin.
