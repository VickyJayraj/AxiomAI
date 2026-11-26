FROM node:24-slim AS web-build
WORKDIR /web
RUN npm install -g pnpm@11.17.0
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY apps/web/ ./
ARG NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY
ARG AXIOM_UPLOAD_MIB=25
ENV NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY=$NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY \
    NEXT_PUBLIC_AXIOM_UPLOAD_MIB=$AXIOM_UPLOAD_MIB NEXT_TELEMETRY_DISABLED=1
RUN pnpm build

FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.10 /uv /usr/local/bin/uv
WORKDIR /app/apps/api
ENV UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1 PYTHONUNBUFFERED=1
COPY apps/api/pyproject.toml apps/api/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY apps/api/axiom ./axiom
COPY apps/api/migrations ./migrations
COPY --from=web-build /web/out /app/apps/web/out
COPY datasets/retail-v1/retail_sales.csv /app/datasets/retail-v1/retail_sales.csv
ARG AXIOM_IMAGE_USER=10001
ARG AXIOM_DATABASE_CA_B64
RUN useradd --system --uid 10001 --no-create-home axiom \
    && install -d -o axiom -g axiom -m 0750 /run/axiom \
    && if [ "$AXIOM_IMAGE_USER" = 0 ]; then \
        apt-get update && apt-get install -y --no-install-recommends libseccomp2 \
        && rm -rf /var/lib/apt/lists/* \
        && useradd --system --uid 10002 --gid axiom --no-create-home axiom-runner; \
    fi \
    && if [ -n "$AXIOM_DATABASE_CA_B64" ]; then \
        printf '%s' "$AXIOM_DATABASE_CA_B64" | base64 -d > /app/database-ca.pem; \
    fi
USER $AXIOM_IMAGE_USER
ENV PATH="/app/apps/api/.venv/bin:$PATH"
EXPOSE 3000
CMD ["python", "-m", "axiom.hosted", "web"]
