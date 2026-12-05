.PHONY: install lint typecheck test eval demo docs docker check clean

PY ?= python

install:          ## editable install with all extras
	$(PY) -m pip install -e ".[dev]"

lint:             ## ruff lint + format check
	ruff check .
	ruff format --check .

typecheck:        ## mypy (strict) on the package
	mypy

test:             ## unit tests
	pytest

eval:             ## offline eval suite; writes docs/EVALS.md source data
	flowcast eval --json-out eval-results.json

demo:             ## end-to-end demo (offline unless XAI_API_KEY is set)
	flowcast demo

docs:             ## regenerate charts, GIF and dashboard screenshot
	flowcast report --out docs/img
	./scripts/screenshot_dashboard.sh

docker:           ## build and run the container demo
	docker build -t flowcast .
	docker run --rm -e XAI_API_KEY flowcast demo

check: lint typecheck test eval   ## everything CI runs

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache eval-results.json
