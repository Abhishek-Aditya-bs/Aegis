"""Acquire-do-release demo. Run after starting the lock cluster.

::

    aegis-lock-example localhost:7001 localhost:7002 localhost:7003
"""

from __future__ import annotations

import sys
import time

from aegis_client import AegisClient, LockHeldByOther


def main() -> int:
    endpoints = sys.argv[1:] or ["localhost:7001"]
    with AegisClient(lock_endpoints=endpoints) as client:
        lock_name = "/example/leader"
        print(f"Acquiring {lock_name} ...")
        try:
            with client.locks.acquire(lock_name) as lock:
                print(f"Acquired with fencing token {lock.fencing_token}")
                print("Doing critical work for 3s ...")
                time.sleep(3)
                print("Releasing on scope exit.")
        except LockHeldByOther as exc:
            print(
                f"Lock held by {exc.holder_session_id} "
                f"(token={exc.fencing_token})",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
