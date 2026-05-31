package io.aegis.kv.service;

import io.aegis.kv.proto.KvEvent;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.function.Consumer;

/**
 * In-process fan-out of K-V events to watch subscribers. Fed from the state
 * machine on every apply on every replica, so a watch attached to <em>any</em>
 * live node receives the same committed event stream.
 *
 * <p>Subscriptions filter by key prefix. Throwing subscribers are removed and
 * never reached again.</p>
 */
public class KvEventBus implements Consumer<KvEvent> {

    private static final Logger log = LoggerFactory.getLogger(KvEventBus.class);

    private final List<Subscription> subs = new CopyOnWriteArrayList<>();

    public Subscription subscribe(String keyPrefix, Consumer<KvEvent> sink) {
        final Subscription s = new Subscription(keyPrefix == null ? "" : keyPrefix, sink, this);
        subs.add(s);
        return s;
    }

    @Override
    public void accept(KvEvent event) {
        for (Subscription s : subs) {
            if (s.matches(event)) {
                try {
                    s.sink.accept(event);
                } catch (RuntimeException e) {
                    log.warn("subscriber for prefix='{}' threw, removing: {}",
                            s.keyPrefix, e.toString());
                    s.cancel();
                }
            }
        }
    }

    public int subscriberCount() {
        return subs.size();
    }

    public static final class Subscription implements AutoCloseable {
        private final String keyPrefix;
        private final Consumer<KvEvent> sink;
        private final KvEventBus owner;

        Subscription(String keyPrefix, Consumer<KvEvent> sink, KvEventBus owner) {
            this.keyPrefix = keyPrefix;
            this.sink = sink;
            this.owner = owner;
        }

        boolean matches(KvEvent event) {
            if (keyPrefix.isEmpty()) return true;
            return event.getEntry().getKey().startsWith(keyPrefix);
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
