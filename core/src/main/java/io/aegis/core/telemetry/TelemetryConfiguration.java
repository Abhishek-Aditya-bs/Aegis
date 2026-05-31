package io.aegis.core.telemetry;

import io.aegis.core.raft.RaftServerHolder;
import io.aegis.core.statemachine.AegisStateMachine;
import io.micrometer.core.instrument.MeterRegistry;
import org.apache.ratis.statemachine.StateMachine;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnClass;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import java.time.Duration;
import java.time.Instant;
import java.util.List;

/**
 * Wires the telemetry layer into core.
 *
 * <p>Two beans:</p>
 * <ul>
 *   <li>{@link RaftMetrics} — polling source for gauges + event listener fan-out.</li>
 *   <li>Snapshot-installed bridge — connects {@link AegisStateMachine}'s snapshot
 *       hook into the {@link RaftMetrics#emitSnapshotInstalled} pathway, so the
 *       snapshot event flows through the same listener set as everything else.</li>
 * </ul>
 *
 * <p>Listener beans are collected via constructor injection of
 * {@code List<RaftEventListener>} — any downstream module (telemetry/) that
 * publishes a {@link RaftEventListener} bean is picked up automatically.</p>
 */
@Configuration
@ConditionalOnClass(MeterRegistry.class)
public class TelemetryConfiguration {

    @Bean(destroyMethod = "close")
    public RaftMetrics raftMetrics(RaftServerHolder holder,
                                   MeterRegistry registry,
                                   List<RaftEventListener> listeners,
                                   StateMachine stateMachine,
                                   @Value("${aegis.telemetry.poll-interval:250ms}") Duration pollInterval) {
        final RaftMetrics metrics = new RaftMetrics(holder, registry, listeners, pollInterval);
        if (stateMachine instanceof AegisStateMachine asm) {
            asm.setSnapshotListener(index -> {
                final var lastTermIndex = holder.lastAppliedTermIndex();
                final long term = lastTermIndex.map(ti -> ti.getTerm()).orElse(0L);
                metrics.emitSnapshotInstalled(term, index, asm.getClass().getSimpleName());
            });
        }
        metrics.start();
        return metrics;
    }

    /** Mark of life — a no-op listener that records the bootstrap so log scraping
     *  can distinguish "we never started" from "no events have happened". */
    @Bean
    public RaftEventListener bootEventListener(RaftServerHolder holder) {
        final Instant bootedAt = Instant.now();
        return event -> {
            // Discard; the listener simply keeps the bean graph non-empty so
            // the listener-collection injection never sees zero listeners.
            if (event == null) {
                throw new IllegalStateException("null event from " + holder.selfId() + " booted at " + bootedAt);
            }
        };
    }
}
