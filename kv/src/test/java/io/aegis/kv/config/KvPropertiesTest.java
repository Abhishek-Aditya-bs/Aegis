package io.aegis.kv.config;

import org.junit.jupiter.api.Test;

import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;

class KvPropertiesTest {

    @Test
    void appliesDefaultsForUnsetValues() {
        final KvProperties p = new KvProperties(0, null, 0);
        assertThat(p.grpcPort()).isEqualTo(7101);
        assertThat(p.grpcShutdownTimeout()).isEqualTo(Duration.ofSeconds(5));
        assertThat(p.maxHistoryPerKey()).isEqualTo(1024);
    }

    @Test
    void preservesExplicitValues() {
        final KvProperties p = new KvProperties(9999, Duration.ofSeconds(30), 64);
        assertThat(p.grpcPort()).isEqualTo(9999);
        assertThat(p.grpcShutdownTimeout()).isEqualTo(Duration.ofSeconds(30));
        assertThat(p.maxHistoryPerKey()).isEqualTo(64);
    }
}
