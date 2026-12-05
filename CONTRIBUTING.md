# Contributing

Thanks for taking a look. FlowCast is small on purpose, and every model is checked by tests and
evals. Please keep it that way.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
make install      # pip install -e ".[dev]"  (includes highspy + matplotlib)
make check        # ruff, mypy --strict, pytest, offline evals
```

## Ground rules

* **Synthetic data only.** Don't commit real network, customer or company data, and keep example
  outputs labelled synthetic.
* **No secrets.** The xAI key comes from `XAI_API_KEY`. `.env` is git-ignored, and
  `.env.example` holds a placeholder.
* **Numbers come from tools.** Agent output must be grounded in tool results. Fix new
  hallucination modes with prompts, tool design or eval cases, not by post-editing answers.
* **Models get invariants.** A new optimization feature ships with an invariant in
  `evaluation.py` or a hand-checkable unit test (see `tests/test_optimize.py::tiny`).
* **Typed and formatted.** Code is `mypy --strict` clean and `ruff format`ted.

## Adding a tool

1. Implement it in `tools.py` inside `build_tools`, returning a JSON-serialisable dict.
2. Give it a precise description and a JSON Schema. Grok reads both.
3. Add a unit test and at least one agent eval case that should trigger it.
4. It is exposed over the xAI API and MCP automatically.

## Commit style

Use short imperative subjects ("Add HiGHS backend"), and explain the why in the body when it
isn't obvious.
