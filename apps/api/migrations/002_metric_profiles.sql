CREATE TABLE metric_profiles (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  revision int NOT NULL,
  mapping jsonb NOT NULL,
  creator text NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY(workspace_id,dataset_id) REFERENCES datasets(workspace_id,id),
  UNIQUE(workspace_id,dataset_id,id),
  UNIQUE(dataset_id,revision)
);
ALTER TABLE runs ADD COLUMN metric_profile_id uuid;
ALTER TABLE runs ADD CONSTRAINT runs_metric_profile_version
  FOREIGN KEY(workspace_id,dataset_id,metric_profile_id) REFERENCES metric_profiles(workspace_id,dataset_id,id);
