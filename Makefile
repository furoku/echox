PYTHON ?= python3
HOST ?= 127.0.0.1
PORT ?= 8000

.PHONY: help setup demo-index serve test

help:
	@echo "EchoX - Local Recall & Contextual Draft Engine"
	@echo ""
	@echo "Targets:"
	@echo "  make setup       Install Python dependencies"
	@echo "  make demo-index  Build index from examples/sample_tweets.js"
	@echo "  make serve       Start local EchoX FastAPI server ($(HOST):$(PORT))"
	@echo "  make test        Run unit and security tests"

setup:
	$(PYTHON) -m pip install -r requirements.txt

demo-index:
	$(PYTHON) build_index.py --archive examples

serve:
	$(PYTHON) -m uvicorn server:app --host $(HOST) --port $(PORT)

test:
	$(PYTHON) -m unittest discover -s tests -p "test_*.py" -v
