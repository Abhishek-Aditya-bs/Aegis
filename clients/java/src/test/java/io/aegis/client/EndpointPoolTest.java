package io.aegis.client;

import io.aegis.client.internal.Endpoint;
import io.aegis.client.internal.EndpointPool;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class EndpointPoolTest {

    @Test
    void rejectsEmptyEndpointList() {
        assertThatThrownBy(() -> new EndpointPool(List.of()))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void exposesConfiguredEndpoints() {
        try (EndpointPool pool = new EndpointPool(List.of(
                new Endpoint("h1", 7001),
                new Endpoint("h2", 7002)))) {
            assertThat(pool.size()).isEqualTo(2);
            assertThat(pool.endpoints()).extracting(Endpoint::host)
                    .containsExactly("h1", "h2");
        }
    }

    @Test
    void cursorAdvanceMovesToNextEndpoint() {
        try (EndpointPool pool = new EndpointPool(List.of(
                new Endpoint("h1", 7001),
                new Endpoint("h2", 7002),
                new Endpoint("h3", 7003)))) {
            final var first = pool.currentChannel();
            pool.markCurrentFailed();
            final var second = pool.currentChannel();
            assertThat(second).isNotSameAs(first);
            pool.markCurrentFailed();
            final var third = pool.currentChannel();
            assertThat(third).isNotSameAs(first).isNotSameAs(second);
            // Wraps around.
            pool.markCurrentFailed();
            assertThat(pool.currentChannel()).isSameAs(first);
        }
    }
}
