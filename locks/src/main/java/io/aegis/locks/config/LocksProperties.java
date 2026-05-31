package io.aegis.locks.config;

import jakarta.validation.constraints.Positive;
import org.springframework.boot.context.properties.ConfigurationProperties;

import java.time.Duration;

/**
 * Tunables for the lock + lease service. Defaults are conservative for a
 * local demo cluster; production tuning lives in the agent's recommendations.
 */
@ConfigurationProperties(prefix = "aegis.locks")
public record LocksProperties(
        @Positive int grpcPort,
        Duration defaultSessionTtl,
        Duration tickInterval,
        Duration grpcShutdownTimeout
) {

    public LocksProperties {
        if (defaultSessionTtl == null) {
            defaultSessionTtl = Duration.ofSeconds(15);
        }
        if (tickInterval == null) {
            tickInterval = Duration.ofMillis(500);
        }
        if (grpcShutdownTimeout == null) {
            grpcShutdownTimeout = Duration.ofSeconds(5);
        }
        if (grpcPort == 0) {
            grpcPort = 7001;
        }
    }
}
