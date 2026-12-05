.PHONY: setup setup-backend setup-frontend dev backend frontend test test-backend test-frontend \
	test-pi-ext lint lint-py lint-ts typecheck format-py migrate migration check clean smoke \
	start install-agent uninstall-agent agent-status

PORT ?= 8002

# --- Setup ---

setup: setup-backend setup-frontend ## Install backend and frontend dependencies

setup-backend:
	cd backend && uv sync

setup-frontend:
	cd frontend && pnpm install

# --- Dev ---

dev: migrate ## Run backend and frontend concurrently (Ctrl-C to stop both)
	@echo "Starting backend on 127.0.0.1:$(PORT) and frontend on :3000..."
	@trap 'kill 0' INT; \
	  $(MAKE) backend & \
	  $(MAKE) frontend & \
	  wait

backend:
	cd backend && uv run uvicorn app.main:app --host 127.0.0.1 --port $(PORT) --reload

frontend:
	cd frontend && pnpm dev

# Backend only, no reload (what the LaunchAgent runs): migrations, then uvicorn.
start:
	cd backend && uv run python -m app.serve

# macOS LaunchAgent: the backend starts at login (stop `make dev` first: same port).
install-agent:
	cd backend && uv run python -m app.launch_agent install

uninstall-agent:
	cd backend && uv run python -m app.launch_agent uninstall

agent-status:
	cd backend && uv run python -m app.launch_agent status

# --- Tests ---

test: test-backend test-frontend test-pi-ext

test-backend:
	cd backend && uv run pytest

test-frontend:
	cd frontend && pnpm test

# Pi extension logic (plain node:test; Node >= 22.18 strips the TypeScript types natively).
test-pi-ext:
	node --test 'backend/app/agent/pi_extension/*.test.ts'

# Manual only: runs the REAL agent CLI of the configured driver (costs tokens) through the running backend,
# on a repo in autonomy=propose. Without EVENT it lists the events ready for the agent.
smoke:
	cd backend && uv run python scripts/smoke.py $(if $(EVENT),--event $(EVENT),) $(if $(DRIVER),--driver $(DRIVER),)

# --- Lint / format / typecheck ---

lint: lint-py lint-ts

lint-py:
	cd backend && uv run ruff check . && uv run ruff format --check .

lint-ts:
	cd frontend && pnpm lint

typecheck:
	cd frontend && pnpm typecheck

format-py:
	cd backend && uv run ruff format . && uv run ruff check --fix .

# Everything that must be green before a roadmap step is considered done.
check: lint-py lint-ts typecheck test-backend test-frontend test-pi-ext

# --- DB ---

migrate:
	cd backend && uv run alembic upgrade head

migration:
	@if [ -z "$(name)" ]; then echo "Usage: make migration name=\"add_x\""; exit 1; fi
	cd backend && uv run alembic revision --autogenerate -m "$(name)"

# --- Cleanup ---

clean:
	rm -rf backend/.pytest_cache backend/.ruff_cache
	rm -rf frontend/.next frontend/node_modules/.cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
