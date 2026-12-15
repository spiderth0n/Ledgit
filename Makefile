PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
DEMO := demo-ledger

.PHONY: help install test lint run demo replin-demo clean

help: ## show this help
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install: ## create a venv and install ledgit with dev tools
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q -e ".[dev]"

test: ## run the test suite
	$(BIN)/pytest -q

lint: ## ruff check
	$(BIN)/ruff check .

run: ## serve the PWA table editor on http://localhost:8765 (seeded demo ledger)
	@test -d $(DEMO)/.git || $(BIN)/ledgit -C $(DEMO) init --seed examples/books/collections >/dev/null
	$(BIN)/ledgit -C $(DEMO) serve

demo: ## put/get/query/history/rollback on a throwaway ledger
	rm -rf $(DEMO)
	$(BIN)/ledgit -C $(DEMO) init --seed examples/books/collections >/dev/null
	@echo "--- books published before 1970, newest first"
	$(BIN)/ledgit -C $(DEMO) query books --where "year<1970" --sort -year --table
	@echo "--- add a book"
	$(BIN)/ledgit -C $(DEMO) put books --set id=hyperion --set title=Hyperion --set author="Dan Simmons" --set year=1989
	@echo "--- a bad record is rejected by the schema"
	-$(BIN)/ledgit -C $(DEMO) put books --set id=bad --set title=Oops
	@echo "--- change it, then look at its history"
	$(BIN)/ledgit -C $(DEMO) put books --set id=hyperion --set title=Hyperion --set author="Dan Simmons" --set year=1989 --set rating=4.4 >/dev/null
	LEDGIT_PRETTY=1 $(BIN)/ledgit -C $(DEMO) history books hyperion
	@echo "--- roll the record back to its first version"
	$(BIN)/ledgit -C $(DEMO) rollback $$($(BIN)/ledgit -C $(DEMO) history books hyperion | $(BIN)/python -c "import json,sys; print(json.load(sys.stdin)[-1]['commit'])") -c books --id hyperion >/dev/null
	$(BIN)/ledgit -C $(DEMO) get books hyperion
	@echo "--- git log"
	git -C $(DEMO) log --oneline

replin-demo: ## package the MCP server with Replin (needs the replin CLI on PATH)
	for t in claude_desktop generic_mcp android_shell ios_shell; do \
		replin convert replin/sample-manifest.json --target $$t --out replin-out || exit 1; \
	done

clean: ## remove build and demo output
	rm -rf $(DEMO) replin-out build dist *.egg-info .pytest_cache .ruff_cache
