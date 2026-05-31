# AEGIS observability stack

Brings up Prometheus + Grafana + Redis to pair with the running AEGIS cluster.

## Run

From the repository root:

```bash
# Lock cluster + observability
docker compose -f docker-compose.yml -f observability/docker-compose.yml up --build

# KV cluster + observability
docker compose -f docker-compose.kv.yml -f observability/docker-compose.yml up --build
```

Open:

- **Grafana** — http://localhost:3000 (admin / admin). The AEGIS Overview dashboard is provisioned automatically.
- **Prometheus** — http://localhost:9090
- **Redis** — `redis://localhost:6379`

## Enable Redis Streams publishing on the AEGIS nodes

Set `AEGIS_TELEMETRY_REDIS_URL` on each lock / kv container (or via `aegis.telemetry.redis.url` in `application.yml`). When the property is set, `TelemetryAutoConfiguration` lights up, the `RedisRaftEventPublisher` bean is registered, and the `RaftMetrics` poll loop fans every event to a Redis Streams entry.

```bash
docker run -e AEGIS_TELEMETRY_REDIS_URL=redis://aegis-redis:6379 ...
```

## Tail the stream from a consumer

```bash
docker exec -it aegis-redis redis-cli XREAD COUNT 10 STREAMS aegis.events 0
# or in real time:
docker exec -it aegis-redis redis-cli XREAD BLOCK 0 STREAMS aegis.events '$'
```

## Metric names

Exposed at `/actuator/prometheus` on each AEGIS node:

| Metric | Type | Notes |
|---|---|---|
| `aegis_raft_term` | gauge | current Raft term |
| `aegis_raft_is_leader` | gauge | 1 if this node is leader |
| `aegis_raft_commit_index` | gauge | last committed log index |
| `aegis_raft_last_applied_index` | gauge | last index applied to the state machine |
| `aegis_raft_log_lag{follower=...}` | gauge | per-follower lag (leader only) |
| `aegis_lease_renewals_total` | counter | locks module only |
| `aegis_lease_expirations_total` | counter | locks module only |
| `aegis_lock_releases_by_expiry_total` | counter | locks module only |
| `aegis_client_request_seconds{quantile=...}` | summary | p50/p90/p99 of gRPC request latency |
