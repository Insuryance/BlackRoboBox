# Common tasks. Run `make help`.
.PHONY: help install test lint types security check evals validate validate-quick demo cov

help:            ## list tasks
	@grep -E '^[a-z-]+:.*##' Makefile | sed 's/:.*##/\t/'

install:         ## editable install with dev + validation extras
	pip install -e ".[dev,validation]"

test:            ## unit tests (~5 s)
	pytest -q

cov:             ## unit tests with coverage
	pytest -q --cov=robot_blackbox --cov-report=term-missing

lint:            ## ruff
	ruff check src tests evals validation examples

types:           ## mypy type check
	mypy src/robot_blackbox

security:        ## bandit code scan + pip-audit dependency audit
	bandit -q -r src && pip-audit --skip-editable

check: lint types test evals  ## everything fast that CI gates on

evals:           ## labelled eval cases (~1 s), updates docs/EVALS.md
	python evals/run.py

validate-quick:  ## physics sims + stress tests, quick (~2 min)
	python validation/run_all.py --quick

validate:        ## full validation, updates docs/VALIDATION.md (~10 min)
	python validation/run_all.py

demo:            ## record a simulated collision and open the report
	rbb demo --open
