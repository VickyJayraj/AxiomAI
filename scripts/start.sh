#!/usr/bin/env bash
set -eu

cd "$(dirname "$0")/.."
project="$(pwd)"
state="$project/.axiom"
api_env="$project/apps/api/.env"
mkdir -p "$state"

if [[ -z "${AXIOM_DATABASE_URL:-}" ]] && ! { [[ -f "$api_env" ]] && grep -q '^AXIOM_DATABASE_URL=' "$api_env"; }; then
  dbport="${AXIOM_DEV_PG_PORT:-55438}"
  cluster="$state/dev-postgres"
  if [[ ! -f "$cluster/PG_VERSION" ]]; then
    initdb -D "$cluster" -U axiom --encoding=UTF8 --no-locale --auth=trust
  fi
  if ! pg_ctl -D "$cluster" status >/dev/null; then
    pg_ctl -D "$cluster" -l "$state/dev-postgres.log" -o "-h 127.0.0.1 -p $dbport" start
  fi
  if [[ "$(psql -h 127.0.0.1 -p "$dbport" -U axiom -d postgres -Atc "SELECT count(*) FROM pg_database WHERE datname='axiom'")" != 1 ]]; then
    createdb -h 127.0.0.1 -p "$dbport" -U axiom axiom
  fi
  export AXIOM_DATABASE_URL="postgresql://axiom@127.0.0.1:$dbport/axiom"
fi

if [[ -z "${AXIOM_DATA_DIR:-}" ]] && ! { [[ -f "$api_env" ]] && grep -q '^AXIOM_DATA_DIR=' "$api_env"; }; then
  export AXIOM_DATA_DIR="$state/dev-objects"
fi
if [[ ! -f "$api_env" && -z "${AXIOM_CLERK_ISSUER:-}" ]]; then
  export AXIOM_DEV_AUTH="${AXIOM_DEV_AUTH:-true}"
fi

pnpm --dir apps/web install --frozen-lockfile
pnpm --dir apps/web build

cd "$project/apps/api"
uv sync --locked --python 3.13
uv run --locked python -m axiom.db
uv run --locked python -m axiom.worker &
worker=$!
uv run --locked uvicorn axiom.api:app --host 127.0.0.1 --port 3000 &
server=$!
trap 'kill "$server" "$worker" 2>/dev/null || true; wait "$server" "$worker" 2>/dev/null || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
wait "$server"
