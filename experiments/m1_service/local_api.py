"""Run only the synthetic local API probe against an isolated test database."""

import os

from psycopg.conninfo import conninfo_to_dict
import uvicorn

from redrag.service.api import create_api
from redrag.service.store import Store


def main():
    conninfo = os.environ.get("REDRAG_TEST_DATABASE_URL", "")
    info = conninfo_to_dict(conninfo)
    if info.get("host") != "127.0.0.1" or (info.get("dbname"), info.get("user")) not in {("redrag_test", "redrag_test"), ("redrag_ci", "redrag_ci")}:
        raise RuntimeError("isolated local database required")
    port = int(os.environ.get("REDRAG_TEST_API_PORT", "0"))
    if not 1024 <= port <= 65535:
        raise RuntimeError("local port required")
    uvicorn.run(create_api(Store(conninfo)), host="127.0.0.1", port=port, access_log=False, log_config=None, log_level="warning")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Synthetic local API could not start") from None
