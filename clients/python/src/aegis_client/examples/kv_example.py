"""Put-watch-get demo. Run after starting the K-V cluster.

::

    aegis-kv-example localhost:7101 localhost:7102 localhost:7103
"""

from __future__ import annotations

import sys
import threading
import time

from aegis_client import AegisClient


def main() -> int:
    endpoints = sys.argv[1:] or ["localhost:7101"]
    with AegisClient(kv_endpoints=endpoints) as client:
        seen = threading.Event()

        def watcher():
            for event in client.kv.watch("/example/"):
                print(
                    f"watch event: type={event.type} "
                    f"key={event.entry.key} "
                    f"value={event.entry.value.decode(errors='replace')} "
                    f"rev={event.entry.mod_revision}"
                )
                seen.set()

        t = threading.Thread(target=watcher, name="kv-watcher", daemon=True)
        t.start()
        time.sleep(0.2)  # give watch time to register

        client.kv.put("/example/key", b"hello")
        entry = client.kv.get("/example/key")
        assert entry is not None
        print(
            f"read value: {entry.value.decode()} (version={entry.version})"
        )

        if not seen.wait(timeout=5.0):
            print("watch did not see the write within 5s", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
