# syntax=docker/dockerfile:1.6
# -----------------------------------------------------------------------------
# AEGIS Locks node — combines M1 (Raft core) + M2 (Lock + Lease gRPC service).
# Builds the Spring Boot fat jar in a layer cache-friendly way and runs it on
# a minimal JRE 25 image.
# -----------------------------------------------------------------------------

FROM maven:3.9.11-eclipse-temurin-21 AS builder
WORKDIR /workspace
# Maven 3.9.11 image ships Temurin 21; pull JDK 25 from openjdk for the build.
RUN apt-get update && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL https://download.java.net/java/GA/jdk25/d20df169a4e6481aa46aef9c46b1bb40/36/GPL/openjdk-25_linux-x64_bin.tar.gz \
        | tar -xz -C /opt \
 && mv /opt/jdk-25 /opt/jdk25
ENV JAVA_HOME=/opt/jdk25
ENV PATH=$JAVA_HOME/bin:$PATH

# Cache dependencies first.
COPY pom.xml .
COPY core/pom.xml core/
COPY locks/pom.xml locks/
RUN mvn -B -ntp -pl core,locks -am dependency:go-offline -DskipTests || true

COPY core core
COPY locks locks
RUN mvn -B -ntp -pl locks -am package -DskipTests

# -----------------------------------------------------------------------------
FROM eclipse-temurin:25-jre AS runtime
WORKDIR /opt/aegis

# iproute2 + iputils-ping for M9 chaos scripts (`tc qdisc add netem ...`,
# `ping`); faketime for clock-skew injection without SYS_TIME capability;
# curl for in-container health checks.
RUN apt-get update && apt-get install -y --no-install-recommends \
        iproute2 iputils-ping faketime curl \
 && rm -rf /var/lib/apt/lists/*

COPY --from=builder /workspace/locks/target/aegis-locks-*.jar /opt/aegis/aegis-locks.jar

ENV AEGIS_HTTP_PORT=8080
ENV AEGIS_GRPC_PORT=7001
ENV AEGIS_STORAGE_DIR=/data

EXPOSE 8080 7001 9001
VOLUME ["/data"]

ENTRYPOINT ["java", \
    "-XX:+UseG1GC", \
    "--enable-native-access=ALL-UNNAMED", \
    "-jar", "/opt/aegis/aegis-locks.jar"]
