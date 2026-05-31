package io.aegis.telemetry;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.aegis.core.telemetry.RaftEvent;
import io.aegis.core.telemetry.RaftEventListener;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.stream.Collectors;

/**
 * Bridges {@link RaftEvent}s into Redis Streams. Each event becomes one
 * {@code XADD} on the configured stream key with a stable field layout —
 * downstream consumers can use {@code XREAD BLOCK 0 STREAMS aegis.events $}
 * to tail in real time.
 *
 * <h3>Field layout</h3>
 * Common to every event:
 * <ul>
 *   <li>{@code type} — event tag (e.g. "leader_changed")</li>
 *   <li>{@code node} — node id that observed the event</li>
 *   <li>{@code at} — ISO-8601 UTC timestamp</li>
 * </ul>
 * Per-type fields are flattened onto the same map (term, leader, follower, etc.)
 * For complex types like {@link RaftEvent.LogLagSampled}, the per-follower
 * list is JSON-serialised into a single {@code follower_lags} field.
 */
public final class RedisRaftEventPublisher implements RaftEventListener, AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(RedisRaftEventPublisher.class);

    private final StreamPublisher publisher;
    private final String streamKey;
    private final ObjectMapper mapper = new ObjectMapper();

    public RedisRaftEventPublisher(StreamPublisher publisher, String streamKey) {
        this.publisher = publisher;
        this.streamKey = streamKey;
    }

    @Override
    public void onEvent(RaftEvent event) {
        final Map<String, String> fields = new LinkedHashMap<>();
        fields.put("type", event.typeTag());
        fields.put("node", event.nodeId());
        fields.put("at", event.at().toString());

        switch (event) {
            case RaftEvent.LeaderChanged e -> {
                fields.put("term", Long.toString(e.term()));
                fields.put("previous_leader", e.previousLeaderId());
                fields.put("new_leader", e.newLeaderId());
            }
            case RaftEvent.TermChanged e -> {
                fields.put("previous_term", Long.toString(e.previousTerm()));
                fields.put("new_term", Long.toString(e.newTerm()));
            }
            case RaftEvent.RoleChanged e -> {
                fields.put("term", Long.toString(e.term()));
                fields.put("previous_role", e.previousRole());
                fields.put("new_role", e.newRole());
            }
            case RaftEvent.LogLagSampled e -> {
                fields.put("commit_index", Long.toString(e.commitIndex()));
                fields.put("follower_lags", encodeLags(e.followerLags()));
            }
            case RaftEvent.SnapshotInstalled e -> {
                fields.put("term", Long.toString(e.term()));
                fields.put("index", Long.toString(e.index()));
                fields.put("state_machine", e.stateMachineClass());
            }
        }

        try {
            publisher.xadd(streamKey, fields);
        } catch (RuntimeException re) {
            // Telemetry must never break the data plane: log + drop.
            log.warn("Redis xadd failed for {}: {}", event.typeTag(), re.toString());
        }
    }

    private String encodeLags(Iterable<RaftEvent.LogLagSampled.FollowerLag> lags) {
        final var asList = java.util.stream.StreamSupport.stream(lags.spliterator(), false)
                .map(f -> Map.of("id", f.followerId(),
                        "match_index", f.matchIndex(),
                        "lag", f.lag()))
                .collect(Collectors.toList());
        try {
            return mapper.writeValueAsString(asList);
        } catch (JsonProcessingException e) {
            return "[]";
        }
    }

    @Override
    public void close() throws Exception {
        publisher.close();
    }
}
