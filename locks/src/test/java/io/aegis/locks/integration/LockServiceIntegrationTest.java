package io.aegis.locks.integration;

import io.aegis.core.raft.RaftClient;
import io.aegis.core.testing.MiniRatisCluster;
import io.aegis.locks.proto.AcquireLockCmd;
import io.aegis.locks.proto.AcquireOutcome;
import io.aegis.locks.proto.CreateSessionCmd;
import io.aegis.locks.proto.GetLockRequest;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.LockCommandResult;
import io.aegis.locks.proto.LockEvent;
import io.aegis.locks.proto.LockQuery;
import io.aegis.locks.proto.LockQueryResult;
import io.aegis.locks.proto.ReleaseLockCmd;
import io.aegis.locks.proto.ReleaseOutcome;
import io.aegis.locks.proto.RenewLeaseCmd;
import io.aegis.locks.proto.TickCmd;
import io.aegis.locks.service.LockCommandSubmitter;
import io.aegis.locks.service.LockEventBus;
import io.aegis.locks.statemachine.LockStateMachine;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * End-to-end test of the lock and lease service: a real 3-node Ratis cluster with {@link LockStateMachine}.
 * Drives the state machine through the Raft client (writes) and Raft read-only
 * path (reads), and verifies linearizable behavior under contention.
 */
@Tag("integration")
class LockServiceIntegrationTest {

    private MiniRatisCluster cluster;
    private final List<LockStateMachine> machines = new ArrayList<>();

    @AfterEach
    void tearDown() throws Exception {
        if (cluster != null) {
            cluster.close();
            // Drain Ratis background threads before the next test claims new ports.
            Thread.sleep(500);
        }
    }

    @Test
    void linearizableAcquireReleaseAcrossReplicas(@TempDir Path tmp) throws Exception {
        startCluster(tmp);

        try (RaftClient client = cluster.newClient()) {
            final LockCommandSubmitter sub = new LockCommandSubmitter(client);
            final String s1 = createSession(sub, 10_000);

            LockCommandResult r = submit(sub, LockCommand.newBuilder()
                    .setAcquire(AcquireLockCmd.newBuilder().setName("/db/leader").setSessionId(s1)));
            assertThat(r.getAcquire().getOutcome()).isEqualTo(AcquireOutcome.ACQUIRED);
            final long token = r.getAcquire().getFencingToken();

            // Every replica should see the same lock.
            await().atMost(Duration.ofSeconds(5))
                    .untilAsserted(() -> assertThat(machines).allSatisfy(m -> {
                        final LockStateMachine.Lock lock = m.lockSnapshot("/db/leader");
                        assertThat(lock).isNotNull();
                        assertThat(lock.sessionId).isEqualTo(s1);
                    }));

            // Linearizable query returns same token.
            final LockQueryResult q = query(sub, LockQuery.newBuilder()
                    .setGetLock(GetLockRequest.newBuilder().setName("/db/leader")));
            assertThat(q.getGetLock().getFencingToken()).isEqualTo(token);

            r = submit(sub, LockCommand.newBuilder()
                    .setRelease(ReleaseLockCmd.newBuilder().setName("/db/leader").setSessionId(s1)));
            assertThat(r.getRelease().getOutcome()).isEqualTo(ReleaseOutcome.RELEASED);
        }
    }

    @Test
    void contendingClientsSeeExactlyOneWinner(@TempDir Path tmp) throws Exception {
        startCluster(tmp);

        try (RaftClient client = cluster.newClient()) {
            final LockCommandSubmitter sub = new LockCommandSubmitter(client);
            final int contenders = 20;
            final List<String> sessions = new ArrayList<>();
            for (int i = 0; i < contenders; i++) {
                sessions.add(createSession(sub, 30_000));
            }

            final ExecutorService pool = Executors.newFixedThreadPool(contenders);
            final CountDownLatch start = new CountDownLatch(1);
            final AtomicInteger acquired = new AtomicInteger();
            final AtomicInteger heldByOther = new AtomicInteger();
            final List<Future<?>> futures = new ArrayList<>();
            try {
                for (String sid : sessions) {
                    futures.add(pool.submit(() -> {
                        start.await();
                        final LockCommandResult res = submit(sub, LockCommand.newBuilder()
                                .setAcquire(AcquireLockCmd.newBuilder().setName("/k").setSessionId(sid)));
                        if (res.getAcquire().getOutcome() == AcquireOutcome.ACQUIRED) {
                            acquired.incrementAndGet();
                        } else if (res.getAcquire().getOutcome() == AcquireOutcome.HELD_BY_OTHER) {
                            heldByOther.incrementAndGet();
                        }
                        return null;
                    }));
                }
                start.countDown();
                for (Future<?> f : futures) f.get(20, TimeUnit.SECONDS);
            } finally {
                pool.shutdownNow();
            }

            assertThat(acquired.get()).isEqualTo(1);
            assertThat(heldByOther.get()).isEqualTo(contenders - 1);
        }
    }

    @Test
    void renewExtendsLeaseAndTickReapsOnlyExpired(@TempDir Path tmp) throws Exception {
        startCluster(tmp);
        try (RaftClient client = cluster.newClient()) {
            final LockCommandSubmitter sub = new LockCommandSubmitter(client);
            final String s1 = createSession(sub, 1500); // 1.5s TTL
            submit(sub, LockCommand.newBuilder()
                    .setAcquire(AcquireLockCmd.newBuilder().setName("/short").setSessionId(s1)));

            // Renew shortly before expiry.
            Thread.sleep(500);
            final LockCommandResult renew = submit(sub, LockCommand.newBuilder()
                    .setRenewLease(RenewLeaseCmd.newBuilder().setSessionId(s1)));
            assertThat(renew.getRenewLease().getFound()).isTrue();

            // Drive a tick.
            submit(sub, LockCommand.newBuilder().setTick(TickCmd.getDefaultInstance()));
            // Should still hold after tick because of renewal.
            await().atMost(Duration.ofSeconds(2))
                    .untilAsserted(() -> assertThat(machines).allSatisfy(m ->
                            assertThat(m.lockSnapshot("/short")).isNotNull()));

            // Now wait past renewed expiry and tick.
            Thread.sleep(2200);
            submit(sub, LockCommand.newBuilder().setTick(TickCmd.getDefaultInstance()));

            await().atMost(Duration.ofSeconds(5))
                    .untilAsserted(() -> assertThat(machines).allSatisfy(m ->
                            assertThat(m.lockSnapshot("/short")).isNull()));
        }
    }

    @Test
    void watchEventsAreObservedOnAllReplicas(@TempDir Path tmp) throws Exception {
        // Replace the SM supplier so each replica wires a bus into its state machine.
        final List<LockEventBus> buses = new ArrayList<>();
        cluster = MiniRatisCluster.start(3, tmp, () -> {
            final LockStateMachine sm = new LockStateMachine();
            final LockEventBus bus = new LockEventBus();
            sm.setEventListener(bus);
            buses.add(bus);
            machines.add(sm);
            return sm;
        });
        cluster.awaitLeader(Duration.ofSeconds(10));

        final List<LockEvent> observed = new ArrayList<>();
        buses.forEach(b -> b.subscribe("", e -> {
            synchronized (observed) {
                observed.add(e);
            }
        }));

        try (RaftClient client = cluster.newClient()) {
            final LockCommandSubmitter sub = new LockCommandSubmitter(client);
            final String s1 = createSession(sub, 10_000);
            submit(sub, LockCommand.newBuilder()
                    .setAcquire(AcquireLockCmd.newBuilder().setName("/w").setSessionId(s1)));
            submit(sub, LockCommand.newBuilder()
                    .setRelease(ReleaseLockCmd.newBuilder().setName("/w").setSessionId(s1)));

            await().atMost(Duration.ofSeconds(5))
                    .untilAsserted(() -> {
                        synchronized (observed) {
                            // One ACQUIRE and one RELEASE per replica.
                            assertThat(observed).hasSize(3 * 2);
                        }
                    });
        }
    }

    // --- helpers ---------------------------------------------------------

    private void startCluster(Path tmp) throws Exception {
        cluster = MiniRatisCluster.start(3, tmp, () -> {
            final LockStateMachine sm = new LockStateMachine();
            machines.add(sm);
            return sm;
        });
        cluster.awaitLeader(Duration.ofSeconds(10));
    }

    private String createSession(LockCommandSubmitter sub, long ttl) throws Exception {
        final String id = UUID.randomUUID().toString();
        submit(sub, LockCommand.newBuilder()
                .setCreateSession(CreateSessionCmd.newBuilder().setSessionId(id).setTtlMs(ttl)));
        return id;
    }

    private LockCommandResult submit(LockCommandSubmitter sub, LockCommand.Builder b) {
        try {
            return sub.submit(b.build());
        } catch (Exception e) {
            throw new RuntimeException(e);
        }
    }

    private LockQueryResult query(LockCommandSubmitter sub, LockQuery.Builder b) throws Exception {
        return sub.query(b.build());
    }

    // Suppress IDE warning about unused ByteString import — used by helpers above.
    @SuppressWarnings("unused")
    private static final Class<?> KEEP_IMPORT = ByteString.class;
}
