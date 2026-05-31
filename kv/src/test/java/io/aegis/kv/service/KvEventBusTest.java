package io.aegis.kv.service;

import com.google.protobuf.ByteString;
import io.aegis.kv.proto.KvEntry;
import io.aegis.kv.proto.KvEvent;
import io.aegis.kv.proto.KvEventType;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class KvEventBusTest {

    @Test
    void deliversEventsMatchingPrefix() {
        final KvEventBus bus = new KvEventBus();
        final List<KvEvent> got = new ArrayList<>();
        bus.subscribe("/svc/", got::add);

        bus.accept(put("/svc/a"));
        bus.accept(put("/other/b"));
        bus.accept(put("/svc/c"));

        assertThat(got).extracting(e -> e.getEntry().getKey())
                .containsExactly("/svc/a", "/svc/c");
    }

    @Test
    void emptyPrefixMatchesEverything() {
        final KvEventBus bus = new KvEventBus();
        final List<KvEvent> got = new ArrayList<>();
        bus.subscribe("", got::add);

        bus.accept(put("a"));
        bus.accept(put("b"));

        assertThat(got).hasSize(2);
    }

    @Test
    void nullPrefixBehavesAsEmpty() {
        final KvEventBus bus = new KvEventBus();
        final List<KvEvent> got = new ArrayList<>();
        bus.subscribe(null, got::add);
        bus.accept(put("anything"));
        assertThat(got).hasSize(1);
    }

    @Test
    void cancellingSubscriptionStopsDelivery() {
        final KvEventBus bus = new KvEventBus();
        final List<KvEvent> got = new ArrayList<>();
        final var sub = bus.subscribe("/a/", got::add);

        bus.accept(put("/a/1"));
        sub.cancel();
        bus.accept(put("/a/2"));

        assertThat(got).hasSize(1);
        assertThat(bus.subscriberCount()).isZero();
    }

    @Test
    void throwingSubscriberIsAutoRemoved() {
        final KvEventBus bus = new KvEventBus();
        bus.subscribe("", e -> {
            throw new RuntimeException("boom");
        });
        assertThat(bus.subscriberCount()).isEqualTo(1);

        bus.accept(put("k"));

        assertThat(bus.subscriberCount()).isZero();
    }

    @Test
    void autoCloseableCancelsSubscription() {
        final KvEventBus bus = new KvEventBus();
        try (var ignored = bus.subscribe("x", e -> { })) {
            assertThat(bus.subscriberCount()).isEqualTo(1);
        }
        assertThat(bus.subscriberCount()).isZero();
    }

    private KvEvent put(String key) {
        return KvEvent.newBuilder()
                .setType(KvEventType.PUT_EVENT)
                .setEntry(KvEntry.newBuilder()
                        .setKey(key)
                        .setValue(ByteString.copyFromUtf8("v"))
                        .setVersion(1)
                        .setModRevision(1)
                        .setEpochMs(1000)
                        .build())
                .build();
    }
}
