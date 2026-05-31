package io.aegis.client.examples;

import io.aegis.client.AegisClient;
import io.aegis.client.kv.WatchHandle;
import io.aegis.kv.proto.KvEntry;

import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Put-watch-get demo. Usage:
 * <pre>
 *   java io.aegis.client.examples.KvExampleApp localhost:7101 [localhost:7102 ...]
 * </pre>
 */
public final class KvExampleApp {

    public static void main(String[] args) throws Exception {
        final String[] endpoints = (args.length == 0)
                ? new String[]{"localhost:7101"}
                : args;

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(endpoints)
                .build()) {

            final CountDownLatch seenWrite = new CountDownLatch(1);

            try (WatchHandle ignored = client.kv().resilientWatch("/example/", e -> {
                System.out.printf("watch event: type=%s key=%s value=%s rev=%d%n",
                        e.getType(),
                        e.getEntry().getKey(),
                        e.getEntry().getValue().toStringUtf8(),
                        e.getEntry().getModRevision());
                seenWrite.countDown();
            })) {
                client.kv().put("/example/key", "hello".getBytes(StandardCharsets.UTF_8));

                final var entry = client.kv().get("/example/key").orElseThrow();
                System.out.println("read value: " + entry.getValue().toStringUtf8()
                        + " (version=" + entry.getVersion() + ")");

                if (!seenWrite.await(5, TimeUnit.SECONDS)) {
                    throw new IllegalStateException("watch did not see the write within 5s");
                }
            }
        }
    }
}
