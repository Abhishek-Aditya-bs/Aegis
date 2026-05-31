package io.aegis.core.telemetry;

import io.aegis.core.raft.RaftServerHolder;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Tags;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import org.apache.ratis.proto.RaftProtos.CommitInfoProto;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Polls {@link RaftServerHolder} on a fixed cadence, surfaces the data as
 * Prometheus gauges, and synthesises {@link RaftEvent}s on state transitions
 * (term change, leader change, role change). Snapshot-installed events come
 * from {@link io.aegis.core.statemachine.AegisStateMachine}.
 *
 * <h3>Why polling, not callbacks?</h3>
 * Ratis 3.x does not expose stable extension hooks for "term changed" /
 * "leader changed" callbacks on every code path. A 250ms poll picks up every
 * meaningful transition without touching internal Ratis APIs, and the small
 * overhead is acceptable for a 5-node coordination cluster.
 *
 * <h3>Registered gauges</h3>
 * <ul>
 *   <li>{@code aegis_raft_term} — current term</li>
 *   <li>{@code aegis_raft_is_leader} — 1 if this node is leader, else 0</li>
 *   <li>{@code aegis_raft_commit_index} — last committed log index</li>
 *   <li>{@code aegis_raft_last_applied_index} — last index applied to the state machine</li>
 *   <li>{@code aegis_raft_log_lag{follower=...}} — per-follower lag (leader only)</li>
 * </ul>
 */
public class RaftMetrics implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(RaftMetrics.class);

    private final RaftServerHolder holder;
    private final MeterRegistry registry;
    private final List<RaftEventListener> listeners;
    private final Duration pollInterval;
    private final ScheduledExecutorService executor;

    /** Latest snapshot of per-follower lag, keyed by follower id. Backs the
     *  per-follower gauges. */
    private final Map<String, AtomicLong> followerLagGauges = new HashMap<>();

    private final AtomicLong termGauge = new AtomicLong(-1L);
    private final AtomicLong isLeaderGauge = new AtomicLong(0L);
    private final AtomicLong commitIndexGauge = new AtomicLong(-1L);
    private final AtomicLong lastAppliedIndexGauge = new AtomicLong(-1L);

    private final AtomicReference<Long> lastTerm = new AtomicReference<>(-1L);
    private final AtomicReference<String> lastLeader = new AtomicReference<>(null);
    private final AtomicReference<String> lastRole = new AtomicReference<>(null);

    private volatile boolean started;

    public RaftMetrics(RaftServerHolder holder,
                       MeterRegistry registry,
                       Collection<RaftEventListener> listeners,
                       Duration pollInterval) {
        this.holder = Objects.requireNonNull(holder);
        this.registry = Objects.requireNonNull(registry);
        this.listeners = (listeners == null) ? List.of() : List.copyOf(listeners);
        this.pollInterval = (pollInterval == null) ? Duration.ofMillis(250) : pollInterval;
        this.executor = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "aegis-raft-metrics");
            t.setDaemon(true);
            return t;
        });
    }

    @PostConstruct
    public void start() {
        if (started) return;
        started = true;
        registerCoreGauges();
        executor.scheduleAtFixedRate(this::pollSafely,
                0, pollInterval.toMillis(), TimeUnit.MILLISECONDS);
        log.info("RaftMetrics started: poll={}ms listeners={}",
                pollInterval.toMillis(), listeners.size());
    }

    @PreDestroy
    @Override
    public void close() {
        if (!started) return;
        started = false;
        executor.shutdownNow();
        try {
            executor.awaitTermination(2, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    /**
     * Snapshot-installed events come from the state machine via {@link io.aegis.core.statemachine.AegisStateMachine}.
     * Public so the state machine can call into a single emission point.
     */
    public void emitSnapshotInstalled(long term, long index, String stateMachineClass) {
        emit(new RaftEvent.SnapshotInstalled(
                holder.selfId(), Instant.now(), term, index, stateMachineClass));
    }

    /** For tests: trigger one poll synchronously instead of waiting for the scheduler. */
    public void pollNow() {
        pollSafely();
    }

    // ------------------------------------------------------------------

    private void registerCoreGauges() {
        final Tags tags = Tags.of("node", holder.selfId());
        Gauge.builder("aegis.raft.term", termGauge, AtomicLong::doubleValue)
                .description("Current Raft term this peer believes in")
                .tags(tags).register(registry);
        Gauge.builder("aegis.raft.is_leader", isLeaderGauge, AtomicLong::doubleValue)
                .description("1 if this peer is currently the Raft leader, else 0")
                .tags(tags).register(registry);
        Gauge.builder("aegis.raft.commit_index", commitIndexGauge, AtomicLong::doubleValue)
                .description("Last committed log index")
                .tags(tags).register(registry);
        Gauge.builder("aegis.raft.last_applied_index", lastAppliedIndexGauge, AtomicLong::doubleValue)
                .description("Last log index applied to the state machine")
                .tags(tags).register(registry);
    }

    private void pollSafely() {
        try {
            poll();
        } catch (RuntimeException e) {
            log.warn("metrics poll failed: {}", e.toString());
        }
    }

    private void poll() {
        // Term + leader + role.
        final long term = holder.currentTerm();
        if (term >= 0) {
            termGauge.set(term);
            final Long prevTerm = lastTerm.getAndSet(term);
            if (prevTerm != null && prevTerm > 0 && prevTerm != term) {
                emit(new RaftEvent.TermChanged(holder.selfId(), Instant.now(), prevTerm, term));
            } else if (prevTerm != null && prevTerm == -1L && term > 0) {
                // First term we've observed.
                emit(new RaftEvent.TermChanged(holder.selfId(), Instant.now(), 0L, term));
            }
        }

        final boolean isLeader = holder.isLeader();
        isLeaderGauge.set(isLeader ? 1L : 0L);

        final String leaderId = holder.currentLeaderId().orElse(null);
        final String prevLeader = lastLeader.getAndSet(leaderId);
        if (!Objects.equals(prevLeader, leaderId)) {
            emit(new RaftEvent.LeaderChanged(
                    holder.selfId(), Instant.now(), term,
                    prevLeader == null ? "" : prevLeader,
                    leaderId == null ? "" : leaderId));
        }

        // Role
        final var roleOpt = holder.currentRole();
        if (roleOpt.isPresent()) {
            final String role = roleOpt.get().getRole().name();
            final String prevRole = lastRole.getAndSet(role);
            if (prevRole != null && !prevRole.equals(role)) {
                emit(new RaftEvent.RoleChanged(holder.selfId(), Instant.now(), term, prevRole, role));
            }
        }

        // Commit / applied indices.
        commitIndexGauge.set(holder.commitIndex());
        holder.lastAppliedTermIndex().ifPresent(ti -> lastAppliedIndexGauge.set(ti.getIndex()));

        // Log lag per follower (only meaningful when leader). Ratis exposes
        // each peer's acknowledged commit index in `getCommitInfos`; lag is
        // leader_commit - peer_commit.
        if (isLeader) {
            sampleFollowerLag();
        } else {
            followerLagGauges.values().forEach(g -> g.set(0L));
        }
    }

    private void sampleFollowerLag() {
        final List<CommitInfoProto> commitInfos = holder.commitInfos();
        if (commitInfos.isEmpty()) return;
        final long leaderCommit = holder.commitIndex();
        final List<RaftEvent.LogLagSampled.FollowerLag> lags = new ArrayList<>();
        for (CommitInfoProto info : commitInfos) {
            final String fid = info.getServer().getId().toStringUtf8();
            if (fid.isEmpty() || fid.equals(holder.selfId())) continue;
            final long peerCommit = info.getCommitIndex();
            final long lag = Math.max(0L, leaderCommit - peerCommit);
            lags.add(new RaftEvent.LogLagSampled.FollowerLag(fid, peerCommit, lag));

            final AtomicLong gauge = followerLagGauges.computeIfAbsent(fid, this::registerFollowerGauge);
            gauge.set(lag);
        }
        if (!lags.isEmpty()) {
            emit(new RaftEvent.LogLagSampled(holder.selfId(), Instant.now(),
                    leaderCommit, Collections.unmodifiableList(lags)));
        }
    }

    private AtomicLong registerFollowerGauge(String followerId) {
        final AtomicLong slot = new AtomicLong(0L);
        Gauge.builder("aegis.raft.log_lag", slot, AtomicLong::doubleValue)
                .description("Leader's view of how many log entries this follower is behind")
                .tags(Tags.of("node", holder.selfId(), "follower", followerId))
                .register(registry);
        return slot;
    }

    private void emit(RaftEvent event) {
        for (RaftEventListener listener : listeners) {
            try {
                listener.onEvent(event);
            } catch (RuntimeException e) {
                log.warn("listener {} threw on {}: {}",
                        listener.getClass().getSimpleName(), event.typeTag(), e.toString());
            }
        }
    }
}
