package io.aegis.client.examples;

import io.aegis.client.AegisClient;
import io.aegis.client.locks.LockHeldByOtherException;
import io.aegis.client.locks.ScopedLock;

import java.time.Duration;

/**
 * Acquire-do-release demo. Usage:
 * <pre>
 *   java io.aegis.client.examples.LockExampleApp localhost:7001 [localhost:7002 ...]
 * </pre>
 */
public final class LockExampleApp {

    public static void main(String[] args) throws Exception {
        final String[] endpoints = (args.length == 0)
                ? new String[]{"localhost:7001"}
                : args;

        try (AegisClient client = AegisClient.builder()
                .lockEndpoints(endpoints)
                .sessionTtl(Duration.ofSeconds(15))
                .renewInterval(Duration.ofSeconds(5))
                .build()) {

            final String lockName = "/example/leader";
            System.out.println("Acquiring " + lockName + " ...");
            try (ScopedLock lock = client.locks().acquire(lockName)) {
                System.out.println("Acquired with fencing token " + lock.fencingToken());
                System.out.println("Doing critical work for 3s ...");
                Thread.sleep(3000);
                System.out.println("Releasing on scope exit.");
            } catch (LockHeldByOtherException held) {
                System.err.println("Lock held by " + held.holderSessionId()
                        + " (token=" + held.fencingToken() + ")");
                System.exit(1);
            }
        }
    }
}
