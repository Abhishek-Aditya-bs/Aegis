package io.aegis.locks;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;

@SpringBootApplication(scanBasePackages = {"io.aegis.core", "io.aegis.locks"})
@ConfigurationPropertiesScan(basePackages = {"io.aegis.core", "io.aegis.locks"})
public class LocksApplication {
    public static void main(String[] args) {
        SpringApplication.run(LocksApplication.class, args);
    }
}
