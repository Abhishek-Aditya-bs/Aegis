package io.aegis.client;

/**
 * Top-level checked-like exception for AEGIS client failures. Unchecked so users
 * don't have to ceremony around every call, but distinct so they can catch only
 * AEGIS-originated issues.
 */
public class AegisClientException extends RuntimeException {

    public AegisClientException(String message) {
        super(message);
    }

    public AegisClientException(String message, Throwable cause) {
        super(message, cause);
    }
}
