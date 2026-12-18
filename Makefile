.PHONY: run
run:
	uv run app/server.py

# Fill the History tab with a week of synthetic traffic, then start the app.
.PHONY: demo
demo:
	uv run app/seed.py --reset
	uv run app/server.py

.PHONY: seed
seed:
	uv run app/seed.py $(ARGS)

lint-fix:
	uv run ruff check --fix

lint-check:
	uv run ruff check

format-fix:
	uv run ruff format

format-check:
	uv run ruff format --check

test:
	uv run pytest -v
