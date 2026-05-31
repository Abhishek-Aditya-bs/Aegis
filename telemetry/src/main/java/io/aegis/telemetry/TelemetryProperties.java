package io.aegis.telemetry;

import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * Tunables for the Redis Streams telemetry sink.
 *
 * <p>Enable by setting {@code aegis.telemetry.redis.url}, e.g.:</p>
 * <pre>
 * aegis:
 *   telemetry:
 *     redis:
 *       url: redis://localhost:6379
 *       stream-key: aegis.events
 *       max-stream-length: 100000
 * </pre>
 */
@ConfigurationProperties(prefix = "aegis.telemetry.redis")
public record TelemetryProperties(
        String url,
        String streamKey,
        long maxStreamLength
) {

    public TelemetryProperties {
        if (streamKey == null || streamKey.isBlank()) {
            streamKey = "aegis.events";
        }
        if (maxStreamLength == 0) {
            // Approx-trim to keep the stream bounded; demo cluster easily emits
            // 1k events/min so 100k = ~100 minutes of replayable history.
            maxStreamLength = 100_000L;
        }
    }

    public boolean enabled() {
        return url != null && !url.isBlank();
    }
}
