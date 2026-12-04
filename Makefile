PYTHON ?= python3
PYTHONPATH := src

.PHONY: test demo degraded serve clean

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -p "test_*.py" -v

demo:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m ortho_kit_recall.cli demo

degraded:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m ortho_kit_recall.cli degraded

serve:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m ortho_kit_recall.server --host 127.0.0.1 --port 8000

clean:
	rm -rf __pycache__ .pytest_cache data/*.sqlite3*
	find src tests -name "__pycache__" -type d -exec rm -rf {} +
