package io.aegis.kv.config;

import jakarta.validation.constraints.Positive;
import org.springframework.boot.context.properties.ConfigurationProperties;

import java.time.Duration;

/**
 * Tunables for the K-V configuration store. Defaults match the demo cluster
 * profile; tighten in production via {@code aegis.kv.*} properties.
 */
@ConfigurationProperties(prefix = "aegis.kv")
public record KvProperties(
        @Positive int grpcPort,
        Duration grpcShutdownTimeout,
        @Positive int maxHistoryPerKey
) {

    public KvProperties {
        if (grpcShutdownTimeout == null) {
            grpcShutdownTimeout = Duration.ofSeconds(5);
        }
        if (grpcPort == 0) {
            grpcPort = 7101;
        }
        if (maxHistoryPerKey == 0) {
            // 0 from defaults means "unset". Use a generous default so the demo
            // can show version history without ever truncating.
            maxHistoryPerKey = 1024;
        }
    }
}
