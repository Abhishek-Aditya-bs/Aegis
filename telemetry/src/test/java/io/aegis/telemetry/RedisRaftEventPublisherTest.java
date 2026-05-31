package io.aegis.telemetry;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.aegis.core.telemetry.RaftEvent;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

class RedisRaftEventPublisherTest {

    private RecordingPublisher publisher;
    private RedisRaftEventPublisher subject;
    private final ObjectMapper mapper = new ObjectMapper();

    @BeforeEach
    void setUp() {
        publisher = new RecordingPublisher();
        subject = new RedisRaftEventPublisher(publisher, "aegis.test");
    }

    @Test
    void encodesLeaderChangedEvent() {
        subject.onEvent(new RaftEvent.LeaderChanged(
                "node1", Instant.parse("2026-05-26T12:00:00Z"), 3, "node2", "node1"));

        assertThat(publisher.entries).hasSize(1);
        final Map<String, String> fields = publisher.entries.getFirst().fields;
        assertThat(fields).containsEntry("type", "leader_changed");
        assertThat(fields).containsEntry("node", "node1");
        assertThat(fields).containsEntry("term", "3");
        assertThat(fields).containsEntry("previous_leader", "node2");
        assertThat(fields).containsEntry("new_leader", "node1");
        assertThat(fields.get("at")).startsWith("2026-05-26T12:00:00");
    }

    @Test
    void encodesTermChangedEvent() {
        subject.onEvent(new RaftEvent.TermChanged("n1", Instant.now(), 2, 3));
        final Map<String, String> fields = publisher.entries.getFirst().fields;
        assertThat(fields).containsEntry("type", "term_changed");
        assertThat(fields).containsEntry("previous_term", "2");
        assertThat(fields).containsEntry("new_term", "3");
    }

    @Test
    void encodesRoleChangedEvent() {
        subject.onEvent(new RaftEvent.RoleChanged("n1", Instant.now(), 3, "FOLLOWER", "LEADER"));
        final Map<String, String> fields = publisher.entries.getFirst().fields;
        assertThat(fields).containsEntry("type", "role_changed");
        assertThat(fields).containsEntry("previous_role", "FOLLOWER");
        assertThat(fields).containsEntry("new_role", "LEADER");
    }

    @Test
    void encodesLogLagSampledWithFollowerJson() throws Exception {
        final var lags = List.of(
                new RaftEvent.LogLagSampled.FollowerLag("n2", 100L, 5L),
                new RaftEvent.LogLagSampled.FollowerLag("n3", 98L, 7L));
        subject.onEvent(new RaftEvent.LogLagSampled("n1", Instant.now(), 105L, lags));

        final Map<String, String> fields = publisher.entries.getFirst().fields;
        assertThat(fields).containsEntry("type", "log_lag_sampled");
        assertThat(fields).containsEntry("commit_index", "105");

        final List<?> decoded = mapper.readValue(fields.get("follower_lags"), List.class);
        assertThat(decoded).hasSize(2);
        @SuppressWarnings("unchecked")
        final Map<String, Object> first = (Map<String, Object>) decoded.getFirst();
        assertThat(first)
                .containsEntry("id", "n2")
                .containsEntry("match_index", 100)
                .containsEntry("lag", 5);
    }

    @Test
    void encodesSnapshotInstalledEvent() {
        subject.onEvent(new RaftEvent.SnapshotInstalled(
                "n1", Instant.now(), 4L, 1234L, "LockStateMachine"));
        final Map<String, String> fields = publisher.entries.getFirst().fields;
        assertThat(fields).containsEntry("type", "snapshot_installed");
        assertThat(fields).containsEntry("index", "1234");
        assertThat(fields).containsEntry("state_machine", "LockStateMachine");
    }

    @Test
    void publishesEveryEventToTheConfiguredStreamKey() {
        for (int i = 0; i < 5; i++) {
            subject.onEvent(new RaftEvent.TermChanged("n1", Instant.now(), i, i + 1));
        }
        assertThat(publisher.entries).hasSize(5);
        assertThat(publisher.entries).allSatisfy(
                e -> assertThat(e.streamKey).isEqualTo("aegis.test"));
    }

    @Test
    void swallowsDownstreamFailuresInsteadOfThrowing() {
        final RedisRaftEventPublisher subject = new RedisRaftEventPublisher(
                (key, fields) -> { throw new RuntimeException("boom"); },
                "aegis.test");
        // Should not propagate.
        subject.onEvent(new RaftEvent.TermChanged("n1", Instant.now(), 1, 2));
    }

    // -- helpers ---------------------------------------------------------

    private static final class RecordingPublisher implements StreamPublisher {
        record Entry(String streamKey, Map<String, String> fields) { }

        final List<Entry> entries = new ArrayList<>();
        private int seq = 0;

        @Override
        public String xadd(String streamKey, Map<String, String> fields) {
            entries.add(new Entry(streamKey, Map.copyOf(fields)));
            return Integer.toString(++seq) + "-0";
        }
    }
}
