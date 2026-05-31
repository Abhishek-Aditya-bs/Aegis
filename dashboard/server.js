// AEGIS dashboard backend.
//
// Tiny Express server that:
//   1. Serves the static UI from ./public.
//   2. Aggregates `/cluster/status` from every node into a single endpoint.
//   3. Tails the Redis Streams telemetry feed via Server-Sent Events.
//   4. Tails the chaos harness events.jsonl file for timeline overlays.
//   5. Proxies the anomaly classifier output (re-runs the classifier on demand
//      against the latest window from Redis + Prometheus).
//
// Designed to be brought up alongside an existing AEGIS cluster:
//
//   docker compose up -d
//   docker compose -f observability/docker-compose.yml up -d
//   cd dashboard && npm install && npm start    # http://localhost:4400
//
// The dashboard is operator-facing; it does not touch any data-plane
// surface. Read-only consumer of the telemetry pipeline plus the chaos log.

const fs = require('fs');
const path = require('path');
const http = require('http');
const express = require('express');

const PORT = parseInt(process.env.AEGIS_DASHBOARD_PORT || '4400', 10);
const CLUSTER = process.env.AEGIS_CLUSTER || 'locks';   // locks | kv
const REDIS_URL = process.env.AEGIS_DASHBOARD_REDIS_URL
                || process.env.AEGIS_AGENT_REDIS_URL
                || 'redis://localhost:6379';
const STREAM_KEY = process.env.AEGIS_AGENT_STREAM || 'aegis.events';
const CHAOS_EVENTS_FILE = process.env.AEGIS_CHAOS_EVENTS
                       || path.resolve(__dirname, '..', 'chaos', 'events.jsonl');

// Port mapping mirrors lib.sh in chaos/.
function hostPortFor(idx) {
  return CLUSTER === 'kv' ? 8180 + idx : 8080 + idx;
}

function nodeName(idx) {
  return CLUSTER === 'kv' ? `kv-node${idx}` : `node${idx}`;
}

const NODE_COUNT = 5;
const NODES = Array.from({ length: NODE_COUNT }, (_, i) => ({
  idx: i + 1,
  id: nodeName(i + 1),
  port: hostPortFor(i + 1),
}));

const app = express();
app.use(express.static(path.join(__dirname, 'public')));

// ---- /api/cluster -----------------------------------------------------------
// One round-trip from the browser → 5 concurrent fetches → one merged view.
app.get('/api/cluster', async (_req, res) => {
  const results = await Promise.all(NODES.map(async (n) => {
    try {
      const data = await fetchJson(`http://localhost:${n.port}/cluster/status`, 1500);
      return { ...n, online: true, ...data };
    } catch (e) {
      return { ...n, online: false, error: String(e?.message || e) };
    }
  }));
  const leader = results.find((r) => r.online && (r.role === 'LEADER' || r.leaderId === r.id));
  res.json({
    cluster: CLUSTER,
    nodes: results,
    leaderId: leader ? leader.id : (results.find((r) => r.online && r.leaderId)?.leaderId ?? null),
    observedAt: new Date().toISOString(),
  });
});

// ---- /api/chaos -------------------------------------------------------------
// Returns the last N lines of chaos/events.jsonl. Newest first.
app.get('/api/chaos', (_req, res) => {
  fs.readFile(CHAOS_EVENTS_FILE, 'utf-8', (err, text) => {
    if (err && err.code === 'ENOENT') {
      return res.json({ events: [], note: 'no chaos/events.jsonl yet' });
    }
    if (err) return res.status(500).json({ error: String(err) });
    const lines = text.split('\n').filter(Boolean);
    const events = lines.map((l) => {
      try { return JSON.parse(l); } catch { return null; }
    }).filter(Boolean).reverse();
    res.json({ events: events.slice(0, 200), count: events.length });
  });
});

// ---- /api/telemetry/stream (SSE) -------------------------------------------
// Server-sent events tailing the Redis Streams feed produced by the telemetry pipeline.
app.get('/api/telemetry/stream', async (req, res) => {
  res.setHeader('Content-Type', 'text/event-stream');
  res.setHeader('Cache-Control', 'no-cache');
  res.setHeader('Connection', 'keep-alive');
  res.flushHeaders?.();

  let redis;
  try {
    const Redis = require('ioredis');
    redis = new Redis(REDIS_URL, { lazyConnect: true, maxRetriesPerRequest: 1 });
    await redis.connect();
  } catch (e) {
    res.write(`event: error\ndata: ${JSON.stringify({ error: String(e?.message || e) })}\n\n`);
    res.end();
    return;
  }

  let cursor = '$';
  let stopped = false;
  req.on('close', () => { stopped = true; try { redis.disconnect(); } catch {} });

  res.write(`event: hello\ndata: ${JSON.stringify({ stream: STREAM_KEY, redis: REDIS_URL })}\n\n`);

  while (!stopped) {
    try {
      const result = await redis.xread('BLOCK', 2000, 'COUNT', 32, 'STREAMS', STREAM_KEY, cursor);
      if (!result) continue;
      for (const [, entries] of result) {
        for (const [id, fieldArr] of entries) {
          cursor = id;
          const fields = {};
          for (let i = 0; i < fieldArr.length; i += 2) {
            fields[fieldArr[i]] = fieldArr[i + 1];
          }
          res.write(`event: telemetry\ndata: ${JSON.stringify({ id, fields })}\n\n`);
        }
      }
    } catch (e) {
      if (stopped) break;
      res.write(`event: error\ndata: ${JSON.stringify({ error: String(e?.message || e) })}\n\n`);
      // back off briefly and try again
      await new Promise((r) => setTimeout(r, 1000));
    }
  }
});

// ---- /api/healthz -----------------------------------------------------------
app.get('/api/healthz', (_req, res) => res.json({ ok: true, cluster: CLUSTER, nodes: NODES }));

// ---- helpers ----------------------------------------------------------------
function fetchJson(url, timeoutMs) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, (resp) => {
      if (resp.statusCode && resp.statusCode >= 400) {
        resp.resume();
        return reject(new Error(`HTTP ${resp.statusCode}`));
      }
      let buf = '';
      resp.on('data', (c) => { buf += c.toString('utf-8'); });
      resp.on('end', () => {
        try { resolve(JSON.parse(buf)); }
        catch (e) { reject(e); }
      });
    });
    req.setTimeout(timeoutMs, () => req.destroy(new Error('timeout')));
    req.on('error', reject);
  });
}

app.listen(PORT, () => {
  console.log(`[aegis-dashboard] cluster=${CLUSTER} port=${PORT} redis=${REDIS_URL}`);
  console.log(`[aegis-dashboard] aggregating ${NODE_COUNT} node HTTP ports: ${NODES.map((n) => n.port).join(', ')}`);
});
