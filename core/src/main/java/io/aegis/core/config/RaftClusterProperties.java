package io.aegis.core.config;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotEmpty;
import jakarta.validation.constraints.NotNull;
import org.springframework.boot.context.properties.ConfigurationProperties;

import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.UUID;

/**
 * Static cluster configuration loaded from {@code aegis.raft.*}.
 *
 * <p>Membership is configured statically at boot. Dynamic membership changes
 * (add/remove peer) are deferred to a later module.</p>
 */
@ConfigurationProperties(prefix = "aegis.raft")
public record RaftClusterProperties(
        @NotBlank String selfId,
        @NotNull UUID groupId,
        @NotNull Path storageDir,
        @NotEmpty List<PeerSpec> peers,
        Duration leaderElectionTimeoutMin,
        Duration leaderElectionTimeoutMax,
        Duration rpcRequestTimeout
) {

    public RaftClusterProperties {
        if (leaderElectionTimeoutMin == null) {
            leaderElectionTimeoutMin = Duration.ofMillis(1500);
        }
        if (leaderElectionTimeoutMax == null) {
            leaderElectionTimeoutMax = Duration.ofMillis(3000);
        }
        if (rpcRequestTimeout == null) {
            rpcRequestTimeout = Duration.ofSeconds(5);
        }
    }

    public PeerSpec self() {
        return peers.stream()
                .filter(p -> p.id().equals(selfId))
                .findFirst()
                .orElseThrow(() -> new IllegalStateException(
                        "self-id '" + selfId + "' not present in peer list"));
    }

    public record PeerSpec(@NotBlank String id, @NotBlank String host, int port) {
        public String address() {
            return host + ":" + port;
        }
    }
}
