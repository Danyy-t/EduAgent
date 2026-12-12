"""Optional PostgreSQL persistence layer."""

try:
    from .postgres import PostgresRepository
except ImportError as exc:  # PostgreSQL extra is installed on demand.
    if exc.name not in {"sqlalchemy", "psycopg"}:
        raise
    PostgresRepository = None  # type: ignore[assignment,misc]

__all__ = ["PostgresRepository"]
