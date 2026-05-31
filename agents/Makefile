.PHONY: test install clean

install:
	pip install -e ".[dev]"

test:
	pytest -q

clean:
	find . -type d -name '__pycache__' -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info .pytest_cache
