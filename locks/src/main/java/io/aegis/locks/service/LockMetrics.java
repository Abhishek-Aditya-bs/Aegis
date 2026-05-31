package io.aegis.locks.service;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;

/**
 * Micrometer-backed counters surfaced by the lock service.
 *
 * <ul>
 *   <li>{@code aegis_lease_renewals_total} — incremented on every successful
 *       lease renewal applied by the state machine.</li>
 *   <li>{@code aegis_lease_expirations_total} — incremented per expired session
 *       when a {@code Tick} command reaps it.</li>
 *   <li>{@code aegis_lock_releases_by_expiry_total} — incremented per lock
 *       released as a side-effect of session expiry.</li>
 * </ul>
 *
 * <p>Held by the state machine; called from {@code apply()} on every replica.
 * The Prometheus scrape sees the same totals everywhere, so a per-node sum
 * gives the cluster-wide cumulative count.</p>
 */
public final class LockMetrics {

    public static final LockMetrics NOOP = new LockMetrics();

    private final Counter renewals;
    private final Counter expirations;
    private final Counter releasesByExpiry;

    private LockMetrics() {
        this.renewals = null;
        this.expirations = null;
        this.releasesByExpiry = null;
    }

    public LockMetrics(MeterRegistry registry, String nodeId) {
        this.renewals = Counter.builder("aegis.lease.renewals")
                .description("Successful lease renewals applied by this replica's state machine")
                .tags("node", nodeId)
                .register(registry);
        this.expirations = Counter.builder("aegis.lease.expirations")
                .description("Sessions reaped by Tick when their lease expired")
                .tags("node", nodeId)
                .register(registry);
        this.releasesByExpiry = Counter.builder("aegis.lock.releases_by_expiry")
                .description("Locks released as a side-effect of session expiry")
                .tags("node", nodeId)
                .register(registry);
    }

    public void recordRenewal() {
        if (renewals != null) renewals.increment();
    }

    public void recordExpirations(int count) {
        if (count <= 0) return;
        if (expirations != null) expirations.increment(count);
    }

    public void recordLocksReleasedByExpiry(int count) {
        if (count <= 0) return;
        if (releasesByExpiry != null) releasesByExpiry.increment(count);
    }
}
