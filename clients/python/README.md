# `aegis-client` (Python)

Idiomatic Python client for the AEGIS distributed coordination service.

## Install (development)

From the repository root:

```bash
cd clients/python
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
make protos       # generate gRPC stubs from ../../locks-api and ../../kv-api
pytest -q
```

## Usage

```python
from aegis_client import AegisClient

with AegisClient(lock_endpoints=["localhost:7001", "localhost:7002"],
                 kv_endpoints=["localhost:7101", "localhost:7102"]) as client:

    # Scoped lock: lease auto-renewed in a background thread while the
    # context is open; released when the context exits or on close().
    with client.locks.acquire("/db/leader") as lock:
        print(f"acquired with fencing token {lock.fencing_token}")
        # critical section

    # K-V
    client.kv.put("/cfg/foo", b"bar")
    entry = client.kv.get("/cfg/foo")
    print(entry.value.decode())

    # Watch (returns an iterator of KvEvent)
    for event in client.kv.watch("/cfg/"):
        print(event.entry.key, "→", event.entry.value)
```

## Layout

- `src/aegis_client/` — public API (`client`, `locks`, `kv`)
- `src/aegis_client/proto/` — generated gRPC stubs (committed; regenerate with `make protos`)
- `tests/` — pytest suite
- `examples/` — runnable scripts
