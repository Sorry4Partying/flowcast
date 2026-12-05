.PHONY: install lint typecheck test eval demo docs web preview serve docker check clean geo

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

docs: web preview ## regenerate static charts, dashboard data, screenshot and preview GIF/MP4
	flowcast report --out docs/img

web:              ## export real model runs to docs/data/flowcast.json for the animated dashboard
	flowcast export-web --out docs/data/flowcast.json

preview:          ## screenshots + animated preview of the dashboard (needs playwright, Chrome, ffmpeg)
	$(PY) scripts/capture.py --site docs --screenshot docs/img/dashboard.png --wait 6
	$(PY) scripts/capture.py --site docs --screenshot docs/img/dashboard-socal.png --query "?zoom=socal" --wait 4 --height 1000
	$(PY) scripts/capture.py --site docs --screenshot docs/img/dashboard-weather.png --query "?view=weather" --wait 4
	$(PY) scripts/capture.py --site docs --gif docs/img/dashboard.gif --mp4 docs/img/dashboard.mp4 \
	  --query "?demo=tour&interval=3200" --seconds 14 --gif-crop-height 1180 --gif-fps 6 --gif-width 720

geo:              ## rebuild package geo data from vendored us-atlas (+ FAA/OurAirports inputs if given)
	$(PY) scripts/build_geo.py --package src/flowcast $(if $(FAA),--faa $(FAA) --ourairports $(OURAIRPORTS),)

serve:            ## serve the dashboard locally at http://localhost:8000
	$(PY) -m http.server 8000 --directory docs

docker:           ## build and run the container demo
	docker build -t flowcast .
	docker run --rm -e XAI_API_KEY flowcast demo

check: lint typecheck test eval   ## everything CI runs

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache eval-results.json
