# syntax=docker/dockerfile:1.6
# -----------------------------------------------------------------------------
# AEGIS KV node — combines the Raft core and the K-V configuration store.
# Builds the Spring Boot fat jar in a layer cache-friendly way and runs it on
# a minimal JRE 25 image.
# -----------------------------------------------------------------------------

FROM maven:3.9.11-eclipse-temurin-21 AS builder
WORKDIR /workspace
# The maven image ships Temurin 21, but the project targets Java 25, so fetch a
# JDK 25 for the build. Use Adoptium's stable, multi-arch "latest GA" API
# (resolves the right binary for amd64/arm64) instead of a hardcoded
# download.java.net URL that is x64-only and 404s once the build is superseded.
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && arch="$(dpkg --print-architecture)" \
 && case "$arch" in \
        amd64) jdkarch=x64 ;; \
        arm64) jdkarch=aarch64 ;; \
        *) echo "unsupported build arch: $arch" >&2; exit 1 ;; \
    esac \
 && mkdir -p /opt/jdk25 \
 && curl -fsSL "https://api.adoptium.net/v3/binary/latest/25/ga/linux/${jdkarch}/jdk/hotspot/normal/eclipse" \
        | tar -xz -C /opt/jdk25 --strip-components=1
ENV JAVA_HOME=/opt/jdk25
ENV PATH=$JAVA_HOME/bin:$PATH

# Copy ALL module poms first: the parent pom enumerates every module, so the
# Maven reactor must see each module directory (with its pom) even for a
# -pl/-am subset build — a missing module dir fails reactor parsing. Poms-only
# also keeps the dependency-cache layer stable across source edits.
COPY pom.xml .
COPY core/pom.xml core/
COPY locks-api/pom.xml locks-api/
COPY locks/pom.xml locks/
COPY kv-api/pom.xml kv-api/
COPY kv/pom.xml kv/
COPY telemetry/pom.xml telemetry/
COPY clients/java/pom.xml clients/java/
RUN mvn -B -ntp -pl kv -am dependency:go-offline -DskipTests || true

# Source for kv + its in-repo deps only (kv -> core, kv-api, telemetry; the
# other modules' poms above suffice for reactor parsing, they aren't built).
COPY core core
COPY kv-api kv-api
COPY telemetry telemetry
COPY kv kv
RUN mvn -B -ntp -pl kv -am package -DskipTests

# -----------------------------------------------------------------------------
FROM eclipse-temurin:25-jre AS runtime
WORKDIR /opt/aegis

# iproute2 + iputils-ping for the chaos scripts (`tc qdisc add netem ...`,
# `ping`); faketime for clock-skew injection without SYS_TIME capability;
# curl for in-container health checks.
RUN apt-get update && apt-get install -y --no-install-recommends \
        iproute2 iputils-ping faketime curl \
 && rm -rf /var/lib/apt/lists/*

# The kv pom sets <classifier>boot</classifier>, so the EXECUTABLE Spring Boot
# fat jar is aegis-kv-*-boot.jar; the plain aegis-kv-*.jar is the thin library
# jar (no Main-Class) and must NOT be the one we run.
COPY --from=builder /workspace/kv/target/aegis-kv-*-boot.jar /opt/aegis/aegis-kv.jar

ENV AEGIS_HTTP_PORT=8080
ENV AEGIS_GRPC_PORT=7101
ENV AEGIS_STORAGE_DIR=/data

EXPOSE 8080 7101 9101
VOLUME ["/data"]

ENTRYPOINT ["java", \
    "-XX:+UseG1GC", \
    "--enable-native-access=ALL-UNNAMED", \
    "-jar", "/opt/aegis/aegis-kv.jar"]
