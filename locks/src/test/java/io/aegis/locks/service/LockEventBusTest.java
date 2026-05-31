package io.aegis.locks.service;

import io.aegis.locks.proto.LockEvent;
import io.aegis.locks.proto.LockEventType;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class LockEventBusTest {

    @Test
    void deliversEventsMatchingTheSubscriberLockName() {
        final LockEventBus bus = new LockEventBus();
        final List<LockEvent> got = new ArrayList<>();
        bus.subscribe("foo", got::add);

        bus.accept(event("foo", LockEventType.ACQUIRED_EVENT));
        bus.accept(event("bar", LockEventType.ACQUIRED_EVENT));

        assertThat(got).hasSize(1);
        assertThat(got.getFirst().getName()).isEqualTo("foo");
    }

    @Test
    void emptyLockNameMatchesAllEvents() {
        final LockEventBus bus = new LockEventBus();
        final List<LockEvent> got = new ArrayList<>();
        bus.subscribe("", got::add);

        bus.accept(event("a", LockEventType.ACQUIRED_EVENT));
        bus.accept(event("b", LockEventType.RELEASED_EVENT));

        assertThat(got).extracting(LockEvent::getName).containsExactly("a", "b");
    }

    @Test
    void cancellingSubscriptionStopsDelivery() {
        final LockEventBus bus = new LockEventBus();
        final List<LockEvent> got = new ArrayList<>();
        final var sub = bus.subscribe("foo", got::add);

        bus.accept(event("foo", LockEventType.ACQUIRED_EVENT));
        sub.cancel();
        bus.accept(event("foo", LockEventType.RELEASED_EVENT));

        assertThat(got).hasSize(1);
        assertThat(bus.subscriberCount()).isZero();
    }

    @Test
    void throwingSubscriberIsAutoRemoved() {
        final LockEventBus bus = new LockEventBus();
        bus.subscribe("foo", e -> {
            throw new RuntimeException("boom");
        });
        assertThat(bus.subscriberCount()).isEqualTo(1);

        bus.accept(event("foo", LockEventType.ACQUIRED_EVENT));

        assertThat(bus.subscriberCount()).isZero();
    }

    @Test
    void autoCloseableCancelsSubscription() {
        final LockEventBus bus = new LockEventBus();
        try (var ignored = bus.subscribe("x", e -> { })) {
            assertThat(bus.subscriberCount()).isEqualTo(1);
        }
        assertThat(bus.subscriberCount()).isZero();
    }

    private LockEvent event(String name, LockEventType type) {
        return LockEvent.newBuilder()
                .setName(name)
                .setType(type)
                .setHolderSessionId("s1")
                .setFencingToken(1)
                .setTimestampEpochMs(1000)
                .build();
    }
}
