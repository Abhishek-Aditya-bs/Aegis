package io.aegis.core.telemetry;

/**
 * Sink for {@link RaftEvent}s. Implementations: Prometheus metric registrar
 * (in {@link RaftMetrics}), Redis Streams publisher (in the telemetry module).
 *
 * <p>Implementations must not block — {@link RaftMetrics} fires events from
 * its polling thread; a slow listener stalls every other listener. Push work
 * to a queue or executor inside the listener if needed.</p>
 */
@FunctionalInterface
public interface RaftEventListener {

    void onEvent(RaftEvent event);
}
