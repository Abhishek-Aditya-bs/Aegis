package io.aegis.core.telemetry;

import java.time.Instant;
import java.util.List;

/**
 * Control-plane events emitted by the data plane. Sealed hierarchy: every event
 * is one of a small, enumerable set so listeners can pattern-switch over it.
 *
 * <p>Events flow {@code data plane → RaftMetrics → registered RaftEventListeners}.
 * Listeners include the Prometheus metric registrar (built in) and the Redis
 * Streams publisher (telemetry module, optional).</p>
 *
 * <p>Every event carries the node id and a UTC timestamp. The node id is
 * crucial: in a 5-node cluster, downstream consumers correlate events by node.</p>
 */
public sealed interface RaftEvent {

    String nodeId();

    Instant at();

    /** Coarse type tag for stream serialization. */
    String typeTag();

    record LeaderChanged(
            String nodeId,
            Instant at,
            long term,
            String previousLeaderId,
            String newLeaderId
    ) implements RaftEvent {
        @Override public String typeTag() { return "leader_changed"; }
    }

    record TermChanged(
            String nodeId,
            Instant at,
            long previousTerm,
            long newTerm
    ) implements RaftEvent {
        @Override public String typeTag() { return "term_changed"; }
    }

    record LogLagSampled(
            String nodeId,
            Instant at,
            long commitIndex,
            List<FollowerLag> followerLags
    ) implements RaftEvent {
        @Override public String typeTag() { return "log_lag_sampled"; }

        public record FollowerLag(String followerId, long matchIndex, long lag) { }
    }

    record SnapshotInstalled(
            String nodeId,
            Instant at,
            long term,
            long index,
            String stateMachineClass
    ) implements RaftEvent {
        @Override public String typeTag() { return "snapshot_installed"; }
    }

    record RoleChanged(
            String nodeId,
            Instant at,
            long term,
            String previousRole,
            String newRole
    ) implements RaftEvent {
        @Override public String typeTag() { return "role_changed"; }
    }
}
