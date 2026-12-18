.PHONY: up down seed seed-instacart reset-live test test-db lint api web experiments clean
SCALE ?= 1
IC_FRACTION ?= 0.10
up:
	docker compose up -d db
down:
	docker compose down
seed:
	cd backend && python scripts/seed.py --scale $(SCALE)
seed-instacart:
	cd backend && python scripts/seed_instacart.py --replace --fraction $(IC_FRACTION)
reset-live:
	cd backend && python scripts/seed.py --live-only
test:
	cd backend && pytest -m "not db and not llm"
test-db:
	cd backend && pytest -m db
lint:
	cd backend && ruff check . && ruff format --check . && mypy app
api:
	cd backend && uvicorn app.main:app --reload --port 8000
web:
	cd frontend && npm run dev
experiments:
	cd backend && python scripts/run_experiments.py --all
clean:
	docker compose down -v
