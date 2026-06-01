# AEGIS dashboard

Operator-facing single-page dashboard for a running AEGIS cluster. Polls
each node's HTTP `/cluster/status` endpoint, tails the Redis Streams
telemetry feed via Server-Sent Events, and overlays chaos events from
`chaos/events.jsonl` on the timeline.

Pure read-only consumer of the data plane's exported telemetry — there's
no mutation path here. Mutation is the config proposer (PRs against the
config repo) and the postmortem drafter (Issues in the incidents repo).

## Quickstart

```bash
# 1. Bring up the cluster + observability stack:
docker compose up -d
docker compose -f docker-compose.yml -f observability/docker-compose.yml up -d
export AEGIS_TELEMETRY_REDIS_URL=redis://localhost:6379   # enable telemetry stream

# 2. Start the dashboard:
cd dashboard
npm install
npm start
# → http://localhost:4400
```

Optional environment:

| Variable | Default | Purpose |
|---|---|---|
| `AEGIS_DASHBOARD_PORT` | `4400` | listen port |
| `AEGIS_CLUSTER` | `locks` | `locks` or `kv` (changes host port range + node names) |
| `AEGIS_DASHBOARD_REDIS_URL` | `redis://localhost:6379` | Redis Streams URL for telemetry |
| `AEGIS_AGENT_STREAM` | `aegis.events` | stream key |
| `AEGIS_CHAOS_EVENTS` | `../chaos/events.jsonl` | chaos overlay file |

## What's on screen

- **Cluster topology** — 5 nodes, current role + term + last-applied index per node. Leader gets a sky-blue pulse; offline nodes go red.
- **Chaos overlay** — last 30 events from `chaos/events.jsonl`. Start events get an amber bar; end events fade to grey.
- **Live telemetry stream** — every Redis Streams entry, colour-coded by severity heuristic (`log_lag_sampled` with `lag >= 200` goes critical, etc).
- **Anomaly signals** — derived live from the SSE feed using a tiny browser-side subset of the classifier's rules. Real classifier anomalies arrive on a separate channel (the classifier CLI; future work to plumb them in).
- **Invariant footer** — small reminder that the LLM never touches the data plane.

## Backend surface

The dashboard's Node/Express server exposes:

| Endpoint | Purpose |
|---|---|
| `GET /api/cluster` | One round-trip fan-out to all 5 node HTTP ports; merged JSON. |
| `GET /api/chaos` | Last 200 lines of `chaos/events.jsonl`, parsed + reversed. |
| `GET /api/telemetry/stream` | SSE: tails the Redis Streams feed in real time. |
| `GET /api/healthz` | self-check |

Front-end is a single static HTML file under `public/` with Tailwind via
CDN. No build step; just `node server.js`.

## Design notes

**Why a tiny Node proxy instead of pure browser fetches?** Two reasons:

1. The Redis protocol isn't speakable from the browser — `ioredis` lives on the server, browsers consume the SSE stream.
2. The browser would need CORS on every node. The Java `ClusterController` does set `@CrossOrigin(*)` so a CORS-free fallback works, but the merged `/api/cluster` endpoint is a single network round-trip instead of five.

**Why not Next.js + shadcn?** The dashboard ships exactly one page and
its purpose is reading the cluster — a single file with Tailwind via CDN
hits the same visual bar without a build step. If a future iteration needs
multi-route navigation or server-rendered React, the cut-over is to drop
`public/index.html` into a Next app's `app/page.tsx` largely unchanged.
