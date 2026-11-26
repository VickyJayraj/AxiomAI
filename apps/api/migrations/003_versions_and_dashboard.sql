ALTER TABLE datasets ADD COLUMN family_id uuid;
UPDATE datasets SET family_id=id;
ALTER TABLE datasets ALTER COLUMN family_id SET NOT NULL;
ALTER TABLE datasets ADD COLUMN version_number int NOT NULL DEFAULT 1 CHECK(version_number>0);
ALTER TABLE datasets ADD CONSTRAINT dataset_version_family
  FOREIGN KEY(workspace_id,family_id) REFERENCES datasets(workspace_id,id);
ALTER TABLE datasets ADD CONSTRAINT dataset_version_number UNIQUE(workspace_id,family_id,version_number);

ALTER TABLE workspaces ADD COLUMN dashboard_title text NOT NULL DEFAULT 'Dashboard';
ALTER TABLE workspaces ADD COLUMN dashboard_revision int NOT NULL DEFAULT 1;
ALTER TABLE pins ADD COLUMN position int NOT NULL DEFAULT 0;
