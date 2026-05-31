package io.aegis.telemetry;

import java.util.Map;

/**
 * Narrow contract for "XADD stream * field val field val ..." style publishing.
 * Abstracted so {@link RedisRaftEventPublisher} can be tested against an
 * in-memory implementation without standing up a real Redis instance.
 */
@FunctionalInterface
public interface StreamPublisher extends AutoCloseable {

    /**
     * Append {@code fields} as a new entry to {@code streamKey}.
     *
     * @return server-assigned entry id, or some non-null string for in-memory impls.
     */
    String xadd(String streamKey, Map<String, String> fields);

    @Override
    default void close() { }
}
