"""Short transactions in the local SDK web service. One pool per Store, never per user."""

from contextlib import contextmanager
from threading import Lock

from psycopg import Connection, Error, OperationalError
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


class _WebConnection(Connection):
    @classmethod
    def connect(cls, *args, **kwargs):
        # Pool workers may log connection exceptions. Keep the DSN out of their messages.
        try:
            return super().connect(*args, **kwargs)
        except (Error, ValueError, TypeError, OSError):
            raise OperationalError("web database unavailable") from None


def _reset(db):
    # The pool has already ended or rolled back the transaction. A reset error
    # makes psycopg discard this session before it can reach another request.
    try:
        db.autocommit = True
        db.execute("DISCARD ALL", prepare=False)
        db.autocommit = False
        db.isolation_level = None
        db.read_only = None
        db.deferrable = None
        db.row_factory = dict_row
        db.prepare_threshold = None
    except (Error, ValueError, TypeError, OSError):
        raise OperationalError("web session reset failed") from None


class WebSessions:
    def __init__(self):
        self._lock = Lock()
        self._users = 0
        self._pool = None

    @contextmanager
    def serve(self, conninfo, *, size=8):
        # Multiple ASGI clients can share the same application in a process.
        with self._lock:
            if not self._users:
                pool = ConnectionPool(
                    conninfo,
                    connection_class=_WebConnection,
                    kwargs={"connect_timeout": 5, "row_factory": dict_row, "prepare_threshold": None},
                    name="redrag-web",
                    min_size=0,
                    max_size=size,
                    timeout=5,
                    max_waiting=32,
                    max_idle=60,
                    max_lifetime=600,
                    check=ConnectionPool.check_connection,
                    reset=_reset,
                    open=False,
                )
                pool.open()
                self._pool = pool
            self._users += 1
        try:
            yield
        finally:
            with self._lock:
                self._users -= 1
                if not self._users:
                    pool, self._pool = self._pool, None
                    pool.close()

    def transaction(self, connect):
        pool = self._pool
        return pool.connection() if pool is not None else connect()
