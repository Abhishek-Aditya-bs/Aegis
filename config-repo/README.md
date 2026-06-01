# AEGIS configuration repository

This directory holds the versioned configuration consumed by the AEGIS data
plane. **The config proposer agent opens pull requests against the files in here**
when telemetry suggests a tuning change. A human reviewer always has the last
word — the agent's only mutation pathway is the PR queue.

## Files

- `aegis-cluster.yml` — Raft + lock + KV tunables. The proposer rewrites this
  file when an anomaly maps to a config change.

## Convention

Keep the file flat and YAML-tagged with units. The proposer reads it with
[`PyYAML`](https://pyyaml.org/wiki/PyYAMLDocumentation) and writes back via
`yaml.safe_dump(..., sort_keys=False)` to preserve the visual order.

When a value is updated, the PR body always includes:

1. The anomaly evidence that motivated the change.
2. The before/after values.
3. The expected effect (qualitative).
4. Rollback instructions (the exact prior YAML key+value).
