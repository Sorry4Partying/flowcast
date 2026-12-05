.PHONY: stream install lint typecheck test eval demo docs web preview serve docker check clean geo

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

stream:           ## replay the synthetic intraday event stream (running totals, nowcast, triggers)
	flowcast stream --every 120

demo:             ## end-to-end demo (offline unless XAI_API_KEY is set)
	flowcast demo

docs: web preview ## regenerate static charts, dashboard data, screenshot and preview GIF/MP4
	flowcast report --out docs/img

web:              ## export real model runs to docs/data/flowcast.json for the animated dashboard
	flowcast export-web --out docs/data/flowcast.json

preview:          ## screenshots + animated previews of the dashboard (needs playwright, Chrome, ffmpeg)
	$(PY) scripts/capture.py --site docs --screenshot docs/img/dashboard.png --query "?t=12:20&speed=12" --wait 6
	$(PY) scripts/capture.py --site docs --screenshot docs/img/dashboard-socal.png --query "?zoom=socal&t=12:20&speed=12" --wait 4 --height 1000
	$(PY) scripts/capture.py --site docs --screenshot docs/img/dashboard-weather.png --query "?view=weather&paused=1&t=15:00" --wait 4
	$(PY) scripts/capture.py --site docs --screenshot docs/img/airport-drawer.png --query "?paused=1&t=14:00&click=ONT" --wait 4 --height 1500
	$(PY) scripts/capture.py --site docs --gif docs/img/dashboard.gif --mp4 docs/img/dashboard.mp4 \
	  --query "?demo=tour&interval=3200&t=11:00&speed=14" --seconds 14 --gif-crop-height 1180 --gif-fps 6 --gif-width 720
	$(PY) scripts/capture.py --site docs --gif docs/img/live-panel.gif --mp4 docs/img/live-panel.mp4 --clip-selector "#live" \
	  --query "?t=12:30&speed=10" --seconds 12 --gif-fps 8 --gif-width 900
	$(PY) scripts/capture.py --site docs --mp4 docs/img/uld-hub-click.mp4 --query "?demo=uld&click=ONT" --seconds 30 --height 900
	$(PY) scripts/capture.py --site docs --mp4 docs/img/capacity-warning.mp4 --query "?demo=capacity" --seconds 34 --height 900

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
