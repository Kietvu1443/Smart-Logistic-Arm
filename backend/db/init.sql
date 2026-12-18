\set ON_ERROR_STOP on
\getenv migration_password KILO_DB_MIGRATION_PASSWORD
\getenv runtime_password KILO_DB_RUNTIME_PASSWORD
\getenv database POSTGRES_DB

CREATE ROLE kilo_migrate LOGIN PASSWORD :'migration_password';
CREATE ROLE kilo_runtime LOGIN PASSWORD :'runtime_password';
ALTER DATABASE :"database" OWNER TO kilo_migrate;
REVOKE ALL ON DATABASE :"database" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database" TO kilo_runtime;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO kilo_runtime;
