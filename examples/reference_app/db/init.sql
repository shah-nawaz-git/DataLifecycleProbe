-- Fixture-only credentials for a disposable local environment.
CREATE ROLE probe_readonly LOGIN PASSWORD 'probe-readonly-password';
GRANT CONNECT ON DATABASE reference TO probe_readonly;
GRANT USAGE ON SCHEMA public TO probe_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO probe_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE app IN SCHEMA public
GRANT SELECT ON TABLES TO probe_readonly;
