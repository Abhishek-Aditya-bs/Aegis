.PHONY: help verify locks-up locks-down kv-up kv-down observability-up observability-down \
        agents-install agents-test agents-classifier agents-proposer-dry \
        chaos chaos-partition chaos-slow chaos-skew chaos-kill chaos-flap chaos-cascade chaos-dry

help:
	@echo "AEGIS make targets"
	@echo ""
	@echo "Build + test:"
	@echo "  verify              mvn -B clean verify (full Java reactor)"
	@echo "  agents-install      pip install -e ./agents[.dev] inside a venv"
	@echo "  agents-test         pytest -q against the agents package"
	@echo ""
	@echo "Stack up/down:"
	@echo "  locks-up            5-node lock cluster"
	@echo "  locks-down          tear down"
	@echo "  kv-up               5-node KV cluster"
	@echo "  kv-down             tear down"
	@echo "  observability-up    Prometheus + Grafana + Redis alongside an existing stack"
	@echo "  observability-down  tear down"
	@echo ""
	@echo "Chaos (requires AEGIS_CLUSTER=locks|kv to target the right stack):"
	@echo "  chaos-partition     ./chaos/partition-leader.sh"
	@echo "  chaos-slow          ./chaos/slow-follower.sh"
	@echo "  chaos-skew          ./chaos/clock-skew.sh"
	@echo "  chaos-kill          ./chaos/kill-and-restore.sh"
	@echo "  chaos-flap          ./chaos/flapping-network.sh"
	@echo "  chaos-cascade       ./chaos/critical-cascade.sh"
	@echo "  chaos-dry           run every script with CHAOS_DRY_RUN=1 (smoke)"

# ---------------------------------------------------------------- Java + Python

verify:
	mvn -B clean verify

agents-install:
	cd agents && python3 -m venv .venv && . .venv/bin/activate && pip install --quiet -e ".[dev]"

agents-test:
	cd agents && . .venv/bin/activate && pytest -q

# ---------------------------------------------------------------- Stacks

locks-up:
	docker compose up --build -d

locks-down:
	docker compose down

kv-up:
	docker compose -f docker-compose.kv.yml up --build -d

kv-down:
	docker compose -f docker-compose.kv.yml down

observability-up:
	docker compose -f docker-compose.yml -f observability/docker-compose.yml up -d --build

observability-down:
	docker compose -f docker-compose.yml -f observability/docker-compose.yml down

# ---------------------------------------------------------------- Chaos

# Use CHAOS_ARGS="..." to pass parameters, e.g. `make chaos-slow CHAOS_ARGS="800 90"`.
CHAOS_ARGS ?=

chaos-partition: ; ./chaos/partition-leader.sh $(CHAOS_ARGS)
chaos-slow:      ; ./chaos/slow-follower.sh $(CHAOS_ARGS)
chaos-skew:      ; ./chaos/clock-skew.sh $(CHAOS_ARGS)
chaos-kill:      ; ./chaos/kill-and-restore.sh $(CHAOS_ARGS)
chaos-flap:      ; ./chaos/flapping-network.sh $(CHAOS_ARGS)
chaos-cascade:   ; ./chaos/critical-cascade.sh

chaos-dry:
	@for s in partition-leader slow-follower clock-skew kill-and-restore flapping-network critical-cascade; do \
	    echo "==> chaos/$$s.sh (dry-run)"; \
	    CHAOS_DRY_RUN=1 ./chaos/$$s.sh || exit $$?; \
	done
