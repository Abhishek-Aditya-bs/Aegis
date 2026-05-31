package io.aegis.kv;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;

@SpringBootApplication(scanBasePackages = {"io.aegis.core", "io.aegis.kv"})
@ConfigurationPropertiesScan(basePackages = {"io.aegis.core", "io.aegis.kv"})
public class KvApplication {
    public static void main(String[] args) {
        SpringApplication.run(KvApplication.class, args);
    }
}
