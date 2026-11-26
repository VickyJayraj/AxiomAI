CREATE TABLE users (
  id text PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE workspaces (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  creator text NOT NULL REFERENCES users(id),
  provider_consent_at timestamptz,
  deleted_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE memberships (
  workspace_id uuid NOT NULL REFERENCES workspaces(id),
  user_id text NOT NULL REFERENCES users(id),
  role text NOT NULL CHECK (role IN ('owner','editor','viewer')),
  PRIMARY KEY(workspace_id,user_id)
);
CREATE INDEX memberships_user ON memberships(user_id,workspace_id);
CREATE TABLE invitations (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id),
  recipient text NOT NULL,
  token_hash text NOT NULL UNIQUE,
  role text NOT NULL CHECK(role IN ('editor','viewer')),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days',
  used_at timestamptz
);
CREATE TABLE datasets (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id),
  creator text NOT NULL REFERENCES users(id),
  name text NOT NULL,
  filename text NOT NULL,
  size_bytes int NOT NULL CHECK(size_bytes BETWEEN 1 AND 26214400),
  status text NOT NULL CHECK(status IN ('awaiting_upload','uploaded','queued','processing','ready','failed','deleting','deleted')),
  source_key text,
  canonical_key text,
  source_sha text,
  canonical_sha text,
  profile jsonb,
  sheet text,
  error text,
  upload_expires_at timestamptz NOT NULL DEFAULT now() + interval '1 hour',
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(workspace_id,id)
);
CREATE INDEX datasets_workspace ON datasets(workspace_id,created_at DESC);
CREATE TABLE threads (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  title text NOT NULL,
  creator text NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY(workspace_id,dataset_id) REFERENCES datasets(workspace_id,id),
  UNIQUE(workspace_id,id,dataset_id)
);
CREATE TABLE runs (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  thread_id uuid NOT NULL,
  actor text NOT NULL REFERENCES users(id),
  question text NOT NULL,
  plan jsonb,
  result jsonb,
  cancelled_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY(workspace_id,thread_id,dataset_id) REFERENCES threads(workspace_id,id,dataset_id),
  UNIQUE(workspace_id,id)
);
CREATE INDEX runs_thread ON runs(thread_id,created_at DESC);
CREATE TABLE jobs (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id),
  kind text NOT NULL CHECK(kind IN ('ingest','analysis','delete')),
  subject_id uuid NOT NULL,
  state text NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','running','retry_wait','succeeded','failed','cancelled')),
  attempt int NOT NULL DEFAULT 0,
  fence int NOT NULL DEFAULT 0,
  lease_until timestamptz,
  ready_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  error text,
  UNIQUE(kind,subject_id)
);
CREATE INDEX jobs_ready ON jobs(kind,ready_at,id) WHERE state IN ('queued','retry_wait');
CREATE INDEX jobs_expired ON jobs(lease_until) WHERE state='running';
CREATE TABLE run_events (
  run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  seq int NOT NULL,
  event text NOT NULL,
  attempt int NOT NULL,
  payload jsonb NOT NULL,
  at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(run_id,seq)
);
CREATE TABLE pins (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL,
  run_id uuid NOT NULL,
  widget_id text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY(workspace_id,run_id) REFERENCES runs(workspace_id,id) ON DELETE CASCADE,
  UNIQUE(workspace_id,run_id,widget_id)
);
CREATE TABLE idempotency (
  workspace_id uuid NOT NULL REFERENCES workspaces(id),
  actor text NOT NULL REFERENCES users(id),
  operation text NOT NULL,
  key text NOT NULL,
  fingerprint text NOT NULL,
  response jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(workspace_id,actor,operation,key)
);
CREATE TABLE audit (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id),
  actor text NOT NULL,
  action text NOT NULL,
  resource_id uuid NOT NULL,
  at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE provider_usage (
  workspace_id uuid NOT NULL,
  run_id uuid NOT NULL,
  call_no int NOT NULL,
  phase text NOT NULL,
  reserved_tokens int NOT NULL,
  actual_tokens int,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(run_id,call_no),
  FOREIGN KEY(workspace_id,run_id) REFERENCES runs(workspace_id,id) ON DELETE CASCADE
);
CREATE INDEX provider_usage_workspace_day ON provider_usage(workspace_id,created_at);
