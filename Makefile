sync: requirements.txt .venv
	uv pip sync requirements.txt

.venv:
	uv venv

requirements.txt: requirements.in pyproject.toml
	uv pip compile requirements.in -o requirements.txt

format:
	.venv/bin/ruff format src tests

lint:
	.venv/bin/ruff check --fix src tests

typecheck:
	.venv/bin/mypy src

test:
	.venv/bin/pytest

test-integration:
	MB_TRAEFIK_INTEGRATION=1 .venv/bin/pytest -m integration

clean: format lint typecheck
