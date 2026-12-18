# Working rules for agents

1. Read `NOTES.md` and `Tourism Routing System - Build Plan.md` before changing code.
2. Use Python 3.12 via `uv` (`uv sync`, `uv run ...`).
3. Before each commit run `uv run pytest`, `uv run ruff check .`, and
   `uv run python scripts/mutation_check.py`.
4. Tests never touch the network. Use `respx` for HTTP and fixed clocks/inputs.
5. Tests are write-once: never edit, rename or delete an existing file under `tests/`
   or `data/fixtures/`. To replace a wrong test, add a new test file and append the old
   node id and reason to `tests/superseded.txt`.
6. Tests assert exact values (not only `len(x) > 0`), one behaviour per test, with no
   `if`/`for` loops in test bodies. Add at least two mutants per new behaviour to
   `scripts/mutation_check.py` and keep all mutants killed.
7. Every outbound OSM HTTP call must go through `app/providers/http.py` (`HttpClient`).
8. Change only the files the task lists; keep unrelated behavior untouched.
9. Thresholds, keyword maps and default visit times live in YAML under `data/`, never in
   code.
