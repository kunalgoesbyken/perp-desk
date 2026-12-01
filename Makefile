API = cd api &&

.PHONY: setup migrate test lint fmt serve eval

setup:
	$(API) uv sync

migrate:
	$(API) uv run desk migrate

test:
	$(API) uv run pytest -q

lint:
	$(API) uv run ruff check . && uv run ruff format --check .

fmt:
	$(API) uv run ruff check --fix . && uv run ruff format .

serve:
	$(API) uv run desk serve

eval:
	$(API) uv run desk eval --profile free && uv run desk eval --profile paid
