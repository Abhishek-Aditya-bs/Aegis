package io.aegis.locks.service;

import io.aegis.locks.proto.LockEvent;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.function.Consumer;

/**
 * Fan-out of lock state-machine events to in-process subscribers (watch streams,
 * metrics emitters). The {@link LockStateMachine} feeds this bus from every apply
 * on every replica; the gRPC service registers a watcher per active watch RPC.
 *
 * <p>Watchers see strictly the events committed on the replica they are connected
 * to; deliberately no buffering — a slow consumer is dropped via the
 * {@link Consumer} contract (it throws or returns, but never blocks the bus).</p>
 */
public class LockEventBus implements Consumer<LockEvent> {

    private static final Logger log = LoggerFactory.getLogger(LockEventBus.class);

    private final List<Subscription> subs = new CopyOnWriteArrayList<>();

    public Subscription subscribe(String lockName, Consumer<LockEvent> sink) {
        final Subscription s = new Subscription(lockName, sink, this);
        subs.add(s);
        return s;
    }

    @Override
    public void accept(LockEvent event) {
        for (Subscription s : subs) {
            if (s.matches(event)) {
                try {
                    s.sink.accept(event);
                } catch (RuntimeException e) {
                    log.warn("subscriber for {} threw, removing: {}", s.lockName, e.toString());
                    s.cancel();
                }
            }
        }
    }

    public int subscriberCount() {
        return subs.size();
    }

    public static final class Subscription implements AutoCloseable {
        private final String lockName;
        private final Consumer<LockEvent> sink;
        private final LockEventBus owner;

        Subscription(String lockName, Consumer<LockEvent> sink, LockEventBus owner) {
            this.lockName = lockName;
            this.sink = sink;
            this.owner = owner;
        }

        boolean matches(LockEvent event) {
            return lockName == null || lockName.isEmpty() || lockName.equals(event.getName());
        }

        public void cancel() {
            owner.subs.remove(this);
        }

        @Override
        public void close() {
            cancel();
        }
    }
}
