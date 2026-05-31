package io.aegis.locks.config;

import org.junit.jupiter.api.Test;

import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;

class LocksPropertiesTest {

    @Test
    void defaultsAppliedWhenAbsent() {
        final LocksProperties p = new LocksProperties(7001, null, null, null);
        assertThat(p.defaultSessionTtl()).isEqualTo(Duration.ofSeconds(15));
        assertThat(p.tickInterval()).isEqualTo(Duration.ofMillis(500));
        assertThat(p.grpcShutdownTimeout()).isEqualTo(Duration.ofSeconds(5));
    }

    @Test
    void zeroPortGetsReplacedByDefault() {
        final LocksProperties p = new LocksProperties(0, Duration.ofSeconds(1), Duration.ofMillis(1), Duration.ofSeconds(1));
        assertThat(p.grpcPort()).isEqualTo(7001);
    }

    @Test
    void preservesExplicitValues() {
        final LocksProperties p = new LocksProperties(
                9999,
                Duration.ofSeconds(30),
                Duration.ofMillis(250),
                Duration.ofSeconds(10));
        assertThat(p.grpcPort()).isEqualTo(9999);
        assertThat(p.defaultSessionTtl()).isEqualTo(Duration.ofSeconds(30));
        assertThat(p.tickInterval()).isEqualTo(Duration.ofMillis(250));
        assertThat(p.grpcShutdownTimeout()).isEqualTo(Duration.ofSeconds(10));
    }
}
