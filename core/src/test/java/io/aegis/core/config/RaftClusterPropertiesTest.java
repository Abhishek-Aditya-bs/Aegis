package io.aegis.core.config;

import io.aegis.core.config.RaftClusterProperties.PeerSpec;
import org.junit.jupiter.api.Test;

import java.nio.file.Paths;
import java.time.Duration;
import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class RaftClusterPropertiesTest {

    private static final UUID GROUP = UUID.fromString("02511d47-d67c-49a3-9011-abb3109a0adc");

    @Test
    void appliesDefaultTimeoutsWhenAbsent() {
        final RaftClusterProperties props = new RaftClusterProperties(
                "n1", GROUP, Paths.get("/tmp/aegis-test"),
                List.of(new PeerSpec("n1", "h", 1)),
                null, null, null);

        assertThat(props.leaderElectionTimeoutMin()).isEqualTo(Duration.ofMillis(1500));
        assertThat(props.leaderElectionTimeoutMax()).isEqualTo(Duration.ofMillis(3000));
        assertThat(props.rpcRequestTimeout()).isEqualTo(Duration.ofSeconds(5));
    }

    @Test
    void preservesExplicitTimeouts() {
        final RaftClusterProperties props = new RaftClusterProperties(
                "n1", GROUP, Paths.get("/tmp"),
                List.of(new PeerSpec("n1", "h", 1)),
                Duration.ofMillis(200), Duration.ofMillis(400), Duration.ofSeconds(2));

        assertThat(props.leaderElectionTimeoutMin()).isEqualTo(Duration.ofMillis(200));
        assertThat(props.leaderElectionTimeoutMax()).isEqualTo(Duration.ofMillis(400));
        assertThat(props.rpcRequestTimeout()).isEqualTo(Duration.ofSeconds(2));
    }

    @Test
    void selfLookupReturnsMatchingPeer() {
        final RaftClusterProperties props = new RaftClusterProperties(
                "n2", GROUP, Paths.get("/tmp"),
                List.of(
                        new PeerSpec("n1", "h1", 1),
                        new PeerSpec("n2", "h2", 2),
                        new PeerSpec("n3", "h3", 3)),
                null, null, null);

        final PeerSpec self = props.self();
        assertThat(self.id()).isEqualTo("n2");
        assertThat(self.address()).isEqualTo("h2:2");
    }

    @Test
    void selfLookupThrowsWhenSelfIdMissingFromPeers() {
        final RaftClusterProperties props = new RaftClusterProperties(
                "missing", GROUP, Paths.get("/tmp"),
                List.of(new PeerSpec("n1", "h1", 1)),
                null, null, null);

        assertThatThrownBy(props::self)
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("missing");
    }

    @Test
    void peerSpecBuildsAddressString() {
        assertThat(new PeerSpec("a", "1.2.3.4", 9090).address()).isEqualTo("1.2.3.4:9090");
    }
}
