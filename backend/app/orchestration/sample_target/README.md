# Sample target (demo only)

Byte-for-byte copies of `samples/postgres/01_schema.sql` and `02_seed_data.sql`: the PostgreSQL
tables and test data the 8-object sample's code needs. M3 (schema and data migration) will create
these from the customer's Oracle schema; until then a demo run prepares them from these files.

They live inside `backend/` because the api and worker containers mount only `backend/`.
`tests/test_migration_runs.py` fails if they drift from `samples/postgres/`.
