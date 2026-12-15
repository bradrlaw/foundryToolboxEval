# Agent Guidance

Project: evaluate a Microsoft Foundry toolbox at tool level (tool tests: direct MCP calls) and agent level (agent evals: an
agent connected to the toolbox, scored by deterministic checks, ASSERT and Foundry's evaluators). Read `README.md`,
`docs\architecture.md` and `docs\plan.md` first.

- Python 3.11+ in `.venv`: `.\.venv\Scripts\pip install -r requirements.txt` (pinned; also installs this repo in editable mode).
  Add dependencies only when needed, to both `requirements.txt` (pinned) and `pyproject.toml` (ranges). Never add
  `azure-ai-projects`: it needs `openai>=3`, which conflicts with assert-ai.
- Tests: `.\.venv\Scripts\python -m unittest discover -s tests`. They run offline and must not depend on Azure or `.env`.
  CI (`.github\workflows\ci.yml`) runs them on Ubuntu with Python 3.11 and 3.14 and on Windows with 3.14, so keep code
  3.11-compatible.
- Each failure carries a reason code (`Failure` in `evals\reasons.py`). Describe new codes in `TOOL_REASONS`,
  `AGENT_REASONS` or `CLOUD_REASONS`; `tests\test_reasons.py` checks.
- Eval data is JSONL validated against `schemas\` plus the rules in `evals\cases.py` (`scripts\validate_eval_jsonl.py`).
  Use synthetic data only. Transcripts imported from real manual evals (`scripts\import_manual_evals.py`) are client
  data: keep them and their sheets in git-ignored folders, out of tracked files, and send them to Foundry only with the
  owner's agreement.
- The judge prompts of this repo's Foundry evaluators are `evals\evaluators\*.md`. A prompt change needs a live
  calibration run (`python -m evals.calibrate_evaluators`, cases in `data\evaluator-calibration\`) before it's trusted.
- The overview deck `docs\foundry-toolbox-eval-overview.pptx` is built by `scripts\deck\`, which has its own
  `requirements.txt` (keep python-pptx out of the root one). Edit `slides_*.py`, then rebuild and verify
  (`scripts\deck\README.md`); never edit the .pptx by hand. Update the deck when a change makes a slide wrong.
- Never commit secrets, tenant-specific values or run output. Local values go in the git-ignored `.env`,
  `config\*.local.json` and `deploy\resources.local.md`.
- Windows paths with backslashes.
