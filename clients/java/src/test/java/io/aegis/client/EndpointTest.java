package io.aegis.client;

import io.aegis.client.internal.Endpoint;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class EndpointTest {

    @Test
    void parseSplitsHostAndPort() {
        final Endpoint e = Endpoint.parse("aegis-node3:7003");
        assertThat(e.host()).isEqualTo("aegis-node3");
        assertThat(e.port()).isEqualTo(7003);
        assertThat(e.authority()).isEqualTo("aegis-node3:7003");
    }

    @Test
    void parseIpv4() {
        assertThat(Endpoint.parse("127.0.0.1:7001"))
                .isEqualTo(new Endpoint("127.0.0.1", 7001));
    }

    @Test
    void parseRejectsMissingPort() {
        assertThatThrownBy(() -> Endpoint.parse("localhost"))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void constructorRejectsBlankHost() {
        assertThatThrownBy(() -> new Endpoint("", 7001))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void constructorRejectsOutOfRangePort() {
        assertThatThrownBy(() -> new Endpoint("h", 0))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new Endpoint("h", 70000))
                .isInstanceOf(IllegalArgumentException.class);
    }
}
