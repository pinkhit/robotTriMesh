
.DEFAULT_GOAL := help

COMPOSE := docker compose
ID ?= robot_001
SAMPLES ?= 100

.PHONY: help build up down robot list connect logs test test-unit test-integration benchmark

help:
	@echo "Robot Triangle Mesh"
	@echo ""
	@echo "Setup:"
	@echo "  make build             Build Docker image"
	@echo "  make up                Start Cloud Service"
	@echo "  make down              Shut down services"
	@echo ""
	@echo "Demo:"
	@echo "  make robot             Start Robot Agent"
	@echo "  make list              List available robots"
	@echo "  make connect           Connect to a robot"
	@echo "  make logs              Follow Cloud Service logs"
	@echo ""
	@echo "Testing:"
	@echo "  make test              Run all tests"
	@echo "  make test-unit         Run unit tests"
	@echo "  make test-integration  Run integration tests"
	@echo "  make benchmark         Measure command-to-Robot-ACK latency"
	@echo ""
	@echo "Override robot ID with ID=robot_002"
	@echo "Override benchmark samples with SAMPLES=200"

build:
	$(COMPOSE) build dev

up:
	$(COMPOSE) up -d cloud

down:
	$(COMPOSE) down

robot:
	$(COMPOSE) run --rm --no-deps robot python3 -m robot.main --robot-id "$(ID)"

list:
	$(COMPOSE) run --rm --no-deps user python3 -m user.main list

connect:
	$(COMPOSE) run --rm --no-deps user python3 -m user.main connect "$(ID)"

logs:
	$(COMPOSE) logs -f cloud

test:
	$(COMPOSE) run --rm --no-deps dev python3 -m pytest -q

test-unit:
	$(COMPOSE) run --rm --no-deps dev python3 -m pytest tests/unit -q

test-integration:
	$(COMPOSE) run --rm --no-deps dev python3 -m pytest tests/integration -q

benchmark:
	$(COMPOSE) run --rm -T --no-deps user python3 -m benchmarks.latency --robot-id "$(ID)" --samples "$(SAMPLES)"
