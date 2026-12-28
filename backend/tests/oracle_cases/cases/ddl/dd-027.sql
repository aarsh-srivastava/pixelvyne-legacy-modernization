-- id: dd-027
-- category: ddl
-- title: Unique index created separately
-- why: CREATE UNIQUE INDEX enforces uniqueness like a constraint. If the planner and the check ignore it, the
-- why: target accepts duplicates Oracle refuses: must not pass.
-- expect table:legacy.unique_ix_t: not_pass
-- file: 01_tables.sql
CREATE TABLE unique_ix_t (
  row_id NUMBER(8) PRIMARY KEY,
  email  VARCHAR2(80)
);
CREATE UNIQUE INDEX unique_ix_t_email ON unique_ix_t (email);
