package io.aegis.telemetry;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

class TelemetryPropertiesTest {

    @Test
    void appliesStreamKeyDefault() {
        final var props = new TelemetryProperties("redis://localhost:6379", null, 0);
        assertThat(props.streamKey()).isEqualTo("aegis.events");
        assertThat(props.maxStreamLength()).isEqualTo(100_000L);
        assertThat(props.enabled()).isTrue();
    }

    @Test
    void blankUrlIsDisabled() {
        assertThat(new TelemetryProperties("", null, 0).enabled()).isFalse();
        assertThat(new TelemetryProperties(null, null, 0).enabled()).isFalse();
    }

    @Test
    void preservesExplicitValues() {
        final var props = new TelemetryProperties("redis://x:1", "custom.stream", 50);
        assertThat(props.streamKey()).isEqualTo("custom.stream");
        assertThat(props.maxStreamLength()).isEqualTo(50);
    }
}
