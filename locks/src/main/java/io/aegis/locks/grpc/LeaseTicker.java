package io.aegis.locks.grpc;

import io.aegis.core.raft.RaftServerHolder;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.TickCmd;
import io.aegis.locks.service.LockCommandSubmitter;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.time.Duration;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/**
 * Periodically submits a {@code TickCmd} through Raft so that expired sessions
 * (and the locks they held) get reaped deterministically. The tick is only
 * dispatched by whichever node is currently leader; followers silently skip.
 *
 * <p>This is the single place where wall-clock time is read for TTL purposes.
 * The Raft entry stamps it as {@code leader_timestamp_ms}; replicas apply
 * against that stamped value.</p>
 */
public class LeaseTicker {

    private static final Logger log = LoggerFactory.getLogger(LeaseTicker.class);

    private final RaftServerHolder holder;
    private final LockCommandSubmitter submitter;
    private final Duration interval;
    private final ScheduledExecutorService executor;

    public LeaseTicker(RaftServerHolder holder, LockCommandSubmitter submitter, Duration interval) {
        this.holder = holder;
        this.submitter = submitter;
        this.interval = interval;
        this.executor = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "aegis-lease-ticker");
            t.setDaemon(true);
            return t;
        });
    }

    @PostConstruct
    public void start() {
        executor.scheduleAtFixedRate(this::tick,
                interval.toMillis(), interval.toMillis(), TimeUnit.MILLISECONDS);
        log.info("lease ticker started, interval={}ms", interval.toMillis());
    }

    @PreDestroy
    public void stop() {
        executor.shutdownNow();
        try {
            executor.awaitTermination(2, TimeUnit.SECONDS);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }

    void tick() {
        if (!holder.isLeader()) {
            return;
        }
        try {
            submitter.submit(LockCommand.newBuilder()
                    .setTick(TickCmd.getDefaultInstance())
                    .build());
        } catch (IOException e) {
            log.debug("tick submit failed (probably leadership change): {}", e.toString());
        }
    }
}
