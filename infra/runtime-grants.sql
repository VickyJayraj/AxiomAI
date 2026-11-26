-- Run as axiom_migrate before boot. The runtime role must already exist.
GRANT USAGE ON SCHEMA public TO axiom_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO axiom_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO axiom_runtime;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO axiom_runtime;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO axiom_runtime;
-- After the first migration, revoke mutation rights on the migration ledger.
-- REVOKE INSERT, UPDATE, DELETE ON TABLE migrations FROM axiom_runtime;
