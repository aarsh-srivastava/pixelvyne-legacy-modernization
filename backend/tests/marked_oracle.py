"""Stand-in for the one query that asks Oracle whether the schema is a throwaway copy."""


class MarkerCursor:
    """Answers source_guard's query, and nothing else."""

    def __init__(self, marked: bool = True):
        self.marked = marked

    def execute(self, sql, **binds):
        assert "user_tables" in sql and "'CURRENT_SCHEMA') = USER" in sql and binds == {"t": "PV_DISPOSABLE_COPY"}, sql

    def fetchone(self):
        return (1 if self.marked else 0,)
