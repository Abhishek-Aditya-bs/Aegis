package io.aegis.core.telemetry;

import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class RaftEventTest {

    private static final Instant NOW = Instant.parse("2026-05-26T12:00:00Z");

    @Test
    void leaderChangedCarriesAllFields() {
        final var e = new RaftEvent.LeaderChanged("node1", NOW, 3, "node2", "node1");
        assertThat(e.typeTag()).isEqualTo("leader_changed");
        assertThat(e.nodeId()).isEqualTo("node1");
        assertThat(e.previousLeaderId()).isEqualTo("node2");
        assertThat(e.newLeaderId()).isEqualTo("node1");
        assertThat(e.term()).isEqualTo(3);
    }

    @Test
    void termChangedCarriesPreviousAndNew() {
        final var e = new RaftEvent.TermChanged("node1", NOW, 2, 3);
        assertThat(e.typeTag()).isEqualTo("term_changed");
        assertThat(e.previousTerm()).isEqualTo(2);
        assertThat(e.newTerm()).isEqualTo(3);
    }

    @Test
    void logLagSampledHoldsFollowerEntries() {
        final var lags = List.of(
                new RaftEvent.LogLagSampled.FollowerLag("n2", 100, 5),
                new RaftEvent.LogLagSampled.FollowerLag("n3", 98, 7));
        final var e = new RaftEvent.LogLagSampled("n1", NOW, 105, lags);
        assertThat(e.typeTag()).isEqualTo("log_lag_sampled");
        assertThat(e.commitIndex()).isEqualTo(105);
        assertThat(e.followerLags()).hasSize(2);
    }

    @Test
    void snapshotInstalledExposesIndexAndStateMachine() {
        final var e = new RaftEvent.SnapshotInstalled("n1", NOW, 4, 1234, "LockStateMachine");
        assertThat(e.typeTag()).isEqualTo("snapshot_installed");
        assertThat(e.index()).isEqualTo(1234);
        assertThat(e.stateMachineClass()).isEqualTo("LockStateMachine");
    }

    @Test
    void roleChangedTracksTransitions() {
        final var e = new RaftEvent.RoleChanged("n1", NOW, 3, "FOLLOWER", "CANDIDATE");
        assertThat(e.typeTag()).isEqualTo("role_changed");
        assertThat(e.previousRole()).isEqualTo("FOLLOWER");
        assertThat(e.newRole()).isEqualTo("CANDIDATE");
    }
}
