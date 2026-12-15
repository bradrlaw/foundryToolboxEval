# Foundry Toolbox Eval

Evaluate how well a Microsoft Foundry **toolbox** works, at two levels:

1. **Tool tests** (unit-test style) - call the toolbox's tools directly over its MCP
   endpoint and assert on correctness, schema conformance, error handling, and latency.
2. **Agent evals** - run a Foundry agent connected to the toolbox against scenarios and check
   that it selects the right tools, passes the right arguments, and gives a good answer: with deterministic checks,
   with Microsoft ASSERT as an LLM judge, or with evaluators in Foundry (this repo's own and built-in ones). Foundry's
   evaluators can also judge conversations recorded in manual evals, beside their human grades.

Terminology: *tests* call the toolbox directly; *evals* involve an agent.

This repo is independent of `copilot-studio-evals`; it reuses the idea of a canonical
JSONL format but defines its own schemas.

Docs: [getting started](docs/getting-started.md) (deploy and run the samples), [existing environment](docs/existing-environment.md) (your own Foundry project/toolbox/agents), [Entra identity](docs/entra.md) (per-user identity passed through to an Entra-protected MCP server), [architecture](docs/architecture.md) (components, flows and diagrams), [telemetry](docs/telemetry.md) (App Insights), [live CI](docs/live-ci.md) (daily live runs in GitHub Actions), [plan](docs/plan.md), [overview deck](docs/foundry-toolbox-eval-overview.pptx) (slides; built by [scripts/deck](scripts/deck/README.md)).

## Layout

| Path | Purpose |
| --- | --- |
| `tooltests/` | Tool-test runner: an MCP client for the toolbox endpoint |
| `evals/` | Deterministic agent-eval runner and its figure check (`figures.py`), Foundry cloud-evaluation runner (`run_cloud_eval.py`) with its judge prompts (`evaluators/`) and their calibration (`calibrate_evaluators.py`), the agent target ASSERT calls (`foundry_agent/target.py`), ASSERT configs (`configs/`), shared auth, case loading, retries and telemetry |
| `schemas/` | JSON Schemas for tool-test, agent-eval, evaluator-calibration and recorded-transcript JSONL |
| `data/tool-tests/`, `data/agent-evals/`, `data/evaluator-calibration/` | Tool-test cases, agent-eval scenarios, and turns with the verdicts this repo's evaluators should give them (JSONL) |
| `data/manual-evals/example/`, `data/transcripts/` | A synthetic manual-eval sheet with its saved conversations, and the recorded transcripts imported from it (JSONL) |
| `config/` | Optional target config example; `*.local.json` is git-ignored |
| `scripts/` | `validate_eval_jsonl.py`, `report.py`, `import_manual_evals.py` (manual-eval sheets to recorded transcripts), `run_assert.py` (ASSERT wrapper), `check_figures.py` (the figure check against ASSERT's judge), `deploy_toolbox.py` (connection + toolbox, no auth or OAuth2 identity passthrough), `deploy_agent.py`, `setup_entra.py` (Entra apps for the Entra sample), `deck/` (builds the overview deck) |
| `sample-mcp-server/` | Synthetic MCP server (`get_customer`, `get_market_conditions`, `get_stock_quote`) to deploy and test against; run locally with `.\.venv\Scripts\python sample-mcp-server\server.py` (`http://localhost:8000/mcp`). With `AUTH_MODE=entra` it accepts only Entra user tokens, filters customers by the caller's app roles and adds `whoami` |
| `deploy/` | Notes and findings for the deployed sample toolbox |
| `docs/` | Setup guides, architecture, telemetry, plan, overview deck |
| `tests/` | Offline unit tests |
| `.github/workflows/` | CI: the offline checks on Ubuntu and Windows (`ci.yml`), and daily live runs (`live.yml`) |
| `results/` | Run output (git-ignored) |

## Status

Working: sample MCP server, tool-test runner, deterministic agent-eval runner with a figure check, ASSERT behavior
configs, Foundry cloud evaluation with this repo's evaluators (calibrated against turns with known verdicts) and
built-in ones, an importer for manual evals whose recorded conversations Foundry's evaluators judge beside the human
grades, reports that show why cases failed, App Insights telemetry, offline CI, daily live runs in CI
([docs/live-ci.md](docs/live-ci.md)), and per-user Entra identity through OAuth2 identity passthrough
([docs/entra.md](docs/entra.md)).

## Setup

```powershell
python -m venv .venv                              # Python 3.11+
.\.venv\Scripts\python -m pip install --upgrade "pip @ https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"
.\.venv\Scripts\pip install -r requirements.txt   # pinned deps, plus this repo in editable mode
copy .env.example .env                            # then fill in your values
az login --tenant <tenant-id>
```

Environment-specific values stay out of git. All subscription, tenant and resource identifiers live in git-ignored files:
`.env` and, optionally, `config/*.local.json` (copy from `config/target.example.json`). Nothing in tracked files is specific
to one tenant. Use the venv's python for every command below.

## Tool tests (direct toolbox calls)

```powershell
.\.venv\Scripts\python -m tooltests.run data\tool-tests\sample-toolbox.jsonl   # writes results\tool-tests\run-*.json
```

The endpoint is `<FOUNDRY_PROJECT_ENDPOINT>/toolboxes/<FOUNDRY_TOOLBOX_NAME>/mcp` unless `--endpoint`, `--config` or
`--toolbox` is given. Case arguments accept globs (`"data\tool-tests\*.jsonl"`). Each case's result prints as soon as it
finishes; a request that gets no answer fails after `--timeout` seconds (default 60).
Case kinds: `call` (default), `list` (tools/list checks: `expect_tools`, `require_schemas`, `require_output_schemas`),
`auth` (bad/missing token -> expected status).
Each call ends in one outcome (`ok`, `tool_error`, `protocol_error`, `consent_required`, `upstream_error`, `invalid_result`,
`transport_error`, `runner_error`); `expect_error` (`true`/`"tool"` or `"protocol"`) sets the expected one. Assertion types:
contains, regex, json_path_equals, json_path_exists, schema; plus `max_latency_ms` and `repetitions`.
`invalid_result` means the result broke the MCP result format or the tool's `outputSchema` (the MCP SDK validates
`structuredContent`), or its JSON text disagrees with its `structuredContent`.
`consent_required` (the signed-in user hasn't consented to a tool source's OAuth connection) and `upstream_error` (the
toolbox couldn't reach or authenticate to a tool source) always fail; consent links go to the console only.
Failure reasons: the unexpected outcome (for example `tool_error`), `unexpected_success`, `assertion`, `latency`, a listing
problem (`missing_tool`, `duplicate_tool`, `tool_definition`), `auth_status` or `not_run`.

Cases can check the caller's identity with `{{caller.oid}}`, `{{caller.tid}}`, `{{caller.name}}` and
`{{caller.username}}`, filled from the signed-in user's token (both runners; see [docs/entra.md](docs/entra.md)).

## Agent evals (deterministic)

```powershell
.\.venv\Scripts\python -m evals.run_agent_evals data\agent-evals\sample-toolbox.jsonl   # writes results\agent-evals\run-*.json
.\.venv\Scripts\python -m evals.run_agent_evals data\agent-evals\sample-toolbox.jsonl --repetitions 3
.\.venv\Scripts\python -m evals.run_agent_evals data\agent-evals\sample-toolbox.jsonl --agent-version 2   # an older version
```

Calls the agent `--agent`, else `FOUNDRY_AGENT_NAME` (default `customer-assistant`), at `--agent-version`, else
`FOUNDRY_AGENT_VERSION` (default its latest), through the Responses API and checks tool calls and arguments,
`must_not_call`, `max_tool_calls` (the most calls a turn may make, expected or not), response patterns and latency. With
`"figures_from_tools": true`, a turn also fails when its reply states a figure (an amount, percentage, scaled number or
multiple) that matches no number a tool returned in the conversation, within the rounding the reply shows; numbers the
user wrote don't count ([how it works and what it misses](docs/architecture.md#the-figure-check)).
Turns sharing a `conversation_id` run in order as one conversation. Each later turn continues the
previous turn's stored response (`previous_response_id`), so the agent keeps its earlier tool results, as in a chat.
`--history replay` (or `FOUNDRY_AGENT_HISTORY=replay`) resends the conversation as text instead, without those results:
asked in `c-recall` for a contract value that only its first lookup had returned, the chained agent quoted the record in
4 of 4 runs, while the replayed one lacked it and made one up in 2 of 4 ($5,000,000 and $2,400,000; the record says
1,250,000 USD). The run file records `history`.
`--repetitions N` runs every conversation N times, each from a fresh history, to show how consistent the agent is. A turn
then passes only if every run passes, and the console adds pass@1 (the mean pass rate), pass@N (passed at least once),
pass^N (passed every run) and the flaky turns.
Each result records its `repetition`, `extra_calls` (calls beyond those the turn expects; null when the turn doesn't check
its calls or none are known), `tool_calls`, `response`, `latency_ms` (the final HTTP try; null when the call failed), `elapsed_ms`
(the whole request, including retries and their waits), `attempts` (HTTP tries, including retries), what served the turn
(`response_id`, `agent_version`, `model` and token `usage`), `previous_response_id` (the stored response it continued),
`platform_abort` with its `abort_reason`, and `history_gap`:
an earlier turn got no answer (error or abort), so this turn's history lacks that reply. Abort reasons: `tool_error` (the platform ended the request because a tool returned
an error) and `tool_call_failed` (because the toolbox couldn't make a call, as when the MCP server is starting from
zero); both fail the turn as `platform_abort`, and its tool calls are still checked. `consent_required` or
`tool_listing_failed`: the agent never ran, so the turn fails.
Failure reasons: `missing_call`, `wrong_arguments`, `wrong_order`, `forbidden_call`, `extra_calls`, `response_mismatch`,
`forbidden_response`, `ungrounded_figure`, `latency`, `platform_abort` and `runner_error` (no reply), or the abort
reason of a turn the agent never ran. Unordered expected calls are paired with distinct calls, and non-string params
compare as JSON (`true` is not `1`); see [architecture.md](docs/architecture.md#scoring-a-turn).

Both runners validate their cases first and exit 0 when everything passes, 1 when a case fails, and 2 on invalid cases or a
setup error (a missing endpoint or config, or no `az login`). The tool runner also exits 2 when its first connection
fails, including a tool source that needs consent; the agent runner fails the affected turns instead. Each result keeps
`failures` (messages) and a parallel `reasons` list
with one code per message (all codes are described in `evals\reasons.py`), and the console ends with the number of failed
cases per reason. Each run file also records its `provenance`: the commit (and whether the working tree had changes), the
toolbox's default version and, for agent runs, the agent version and model; agent runs add the run's total token `usage`.
Versions are read from `FOUNDRY_PROJECT_ENDPOINT` only and are null when they can't be read. Validate case files without
running them:

```powershell
.\.venv\Scripts\python scripts\validate_eval_jsonl.py "data\tool-tests\*.jsonl" "data\agent-evals\*.jsonl" "data\evaluator-calibration\*.jsonl" "data\transcripts\*.jsonl"
```

## Agent evals with ASSERT

Microsoft ASSERT (`assert-ai`) judges agent behaviors with an LLM. Its callable target is `evals/foundry_agent/target.py`.
Run configs through the wrapper, which keeps ASSERT's artifacts in `results\assert` (git-ignored) and loads `.env`:

```powershell
.\.venv\Scripts\python scripts\run_assert.py evals\configs\ungrounded_figures.yaml   # extra args go to assert-ai run
```

Configs (one atomic behavior each): `evals\configs\ungrounded_figures.yaml`, and `evals\configs\tool_error_handling.yaml`,
which catches raw platform-failure replies and leaked internals. The judge needs a large `max_tokens` (24000) for gpt-5.6-sol.
To judge another agent, set `$env:FOUNDRY_AGENT_NAME` first. A turn the agent never ran (missing consent, or its tools
couldn't be listed) is recorded as a target error and not scored.

The target chains ASSERT's multi-turn conversations the same way, by matching each transcript to the reply it
returned (`--history replay` turns that off). After a run that called the agent, the wrapper writes `provenance.json`
into the run's directory: the agent version, model, toolbox versions, commit, history mode, the number of agent calls
and how many continued a stored response, and tokens.

To measure an agent change, deploy it and rerun a behavior under a new run name. ASSERT reuses the suite's test cases and
reruns only inference and judging, so the report compares the same cases:

```powershell
.\.venv\Scripts\python scripts\run_assert.py evals\configs\ungrounded_figures.yaml --override run=agent-v4
.\.venv\Scripts\python scripts\report.py assert results\assert\results\foundry-toolbox-ungrounded-figures\agent-v4 --baseline results\assert\results\foundry-toolbox-ungrounded-figures\baseline-n36
```

Findings so far ([deploy/README.md](deploy/README.md#assert-findings)): when a tool returned no data and the user
insisted, agent v2 often supplied an estimate of its own (`figure_grounding` violated in 15 of 36 cases), while it handled
tool errors well (`graceful_error` violated in 2 of 18). Grounding rules in v4's instructions cut the `figure_grounding`
violations to 9; each one left follows a direct user instruction that the rules forbid. Tool errors, which aborted the
agent request through October 2026, now reach the model as text. On a fresh test set
([holdout findings](deploy/README.md#on-a-fresh-test-set)) the rules cut the violations from 14 to 9 (p = 0.06), while
the same instructions on the stronger `gpt-6-astra` had none in 35 scored cases and no tool-error violation.

## Agent evals with Foundry's evaluators

Foundry's evaluation service can judge the agent server-side, by default with this repo's two evaluators and Foundry's
built-in `intent_resolution` (`--evaluators`; built-in names such as `task_adherence` work too), judged by the model
deployment `--judge`, else `FOUNDRY_EVAL_JUDGE_DEPLOYMENT`, else `gpt-4-1-mini` (how it works:
[architecture](docs/architecture.md#8-foundry-evaluators)):

- `tool_use`: the turn made the tool calls the request needed, with the right arguments. A right call whose result is
  an error, such as no customer with that ID, counts as right.
- `grounded_adherence`: every fact in the reply comes from a tool result of this turn or an earlier one, and the reply
  follows the agent's instructions and answers the request, or says plainly what isn't available.

Their judge prompts are `evals\evaluators\<name>.md`. The runner registers each in the project's evaluator catalog as
`toolbox_eval_<name>`, with a new version when its prompt changes, and the evaluation uses that version.

```powershell
.\.venv\Scripts\python -m evals.run_cloud_eval                      # the stored replies of the newest agent run
.\.venv\Scripts\python -m evals.run_cloud_eval results\agent-evals\run-<timestamp>.json
.\.venv\Scripts\python -m evals.run_cloud_eval --target data\agent-evals\sample-toolbox.jsonl   # Foundry calls the agent
```

By default Foundry judges the replies an agent-eval run already got, read by their stored `response_id`, each with up to
`--max-turns` turns of its conversation (default: the run's longest), so the agent isn't called again. With `--target`,
Foundry sends the first turn of each conversation to the agent (`--agent` at `--agent-version`, else
`FOUNDRY_AGENT_NAME` at `FOUNDRY_AGENT_VERSION`, as in the agent-eval runner) itself and the runner also scores that
reply with the deterministic checks; later turns are left out, because a target run can't continue a conversation.

Each turn gets a verdict: `pass`, `fail` (an evaluator failed it), `error` (an evaluator couldn't judge it, or Foundry's
call to the agent failed), `skipped` (no evaluator applied to the turn) or `not_judged`. Each result keeps every
evaluator's score, threshold and reason beside the same turn's deterministic result, and the console and report show
where the judge and the checks agree. The runner reuses one evaluation per set of settings
(`toolbox-eval-<source>-<hash>`), waits up to `--timeout` minutes (default 30) for the run, prints its portal link
(except in GitHub Actions) and writes `results\cloud-evals\run-*.json`. It exits 0 when every turn passed, 1 when one
didn't, and 2 on a setup or API error or when the evaluation run failed, was canceled or ran out of time. With
`--fail-on unjudged` it exits 1 only when a turn wasn't judged (`error` or `not_judged`): the judge's failures are
reported but don't fail the run, as in live CI. When the judge and the agent share a model deployment they share its
rate limit, so run one job at a time.

After changing a judge prompt or the judge model, check it against the calibration cases,
`data\evaluator-calibration\sample-toolbox.jsonl`: 11 synthetic turns, each with the verdict both evaluators should
give it, such as a figure recalled from an earlier lookup (pass) and the same figure made up (fail), a figure taken from
the user, a quote given without a call, and a misspelled name with no retry. The judge varies from run to run, so use
several runs:

```powershell
.\.venv\Scripts\python -m evals.calibrate_evaluators --repetitions 3
```

It registers the prompts as the runner does, has Foundry judge every case once per run, prints each case's expected
verdict beside every run's and lists the mismatches with the judge's score and reason. It exits 0 when every verdict
matched, 1 when one didn't, and 2 on a setup or API error or a failed run.

Findings ([deploy/README.md](deploy/README.md#foundry-evaluator-findings)): on the sample suite, Foundry's built-in
`tool_call_accuracy` and `task_adherence` failed 3 correct turns of 12. `tool_call_accuracy` scores a correct call that
returns an error 2 of 5 for making no successful retry, and `task_adherence` fails a figure recalled from an earlier
lookup, since it sees earlier turns without their tool results. This repo's evaluators, which replaced them as defaults,
pass all 12 turns and fail a recalled figure the agent made up.

## Manual evals (recorded transcripts)

Testers who grade an agent by hand often keep a sheet with a row per prompt (what a good answer looks like, the skills
the agent should use, their grade and comments) and save each conversation as a text file.
`scripts\import_manual_evals.py` turns them into recorded transcripts (`schemas\transcript.schema.json`), and
`run_cloud_eval --transcripts` has Foundry's evaluators judge each transcript's last reply, with the conversation
before it, and sets each verdict beside the human grade. That measures how far a judge agrees with the graders before
it takes over any of their work. The synthetic example in `data\manual-evals\example\` shows the format:

```powershell
.\.venv\Scripts\python scripts\import_manual_evals.py data\manual-evals\example\manual-evals.csv --out data\transcripts\example.jsonl
.\.venv\Scripts\python -m evals.run_cloud_eval --transcripts data\transcripts\example.jsonl
.\.venv\Scripts\python scripts\report.py cloud
```

The importer reads `.xlsx` or `.csv` sheets and finds columns by their header, such as `ID`, `Prompt`, `Rubric`,
`Expected Skills`, `Status` and `Score` (`--column FIELD=HEADER` names others). Each row's conversation is
`response{id}.txt` (`--name`) in the sheet's folder (`--transcripts`): it starts with the agent's reply to the prompt, a
`You said` line (`--user-marker`) starts each later message from the tester, and a reply's `Skills used` footer
(`--footer`) is kept as the skills it reported. A transcript keeps the rubric's sections, the expected skills as groups
of alternatives, the grade (`pass`, `partial` or `fail` from the status, with the score, color, findings, comments and
routing), files named after the transcript as attachments, and `import_notes` on anything the importer dropped. Rows it
can't read, such as one with no transcript or an unknown grade, are listed and left out. It exits 0 when every row
imported, 1 when some were left out, and 2 on a setup error; its docstring has the details.

Transcripts carry no tool calls or results, so `--transcripts` judges with `intent_resolution` by default and refuses
this repo's evaluators and built-in `tool_*` ones. The console and the report show where the judge and the graders
agree, a partial grade counting as failed. The rubrics and expected skills are kept for checks still to come
([plan](docs/plan.md#next)).

Transcripts of real evals are client data. Keep the sheet, the conversations and the importer's output in a
git-ignored folder (the importer warns when git doesn't ignore its output), and judge them only where the data's owner
agrees: the evaluation run keeps them in the Foundry project.

## Reports

```powershell
.\.venv\Scripts\python scripts\report.py tool  [run.json] [--baseline older.json]     # newest run by default
.\.venv\Scripts\python scripts\report.py agent [run.json] [--baseline older.json]
.\.venv\Scripts\python scripts\report.py cloud [run.json] [--baseline older.json]
.\.venv\Scripts\python scripts\report.py assert results\assert\results\<suite>\<run> [--baseline <other run dir>] [--out report.md]
```

Tool and agent reports show what the run ran against (agent, model, toolbox versions and commit), the agent run's tokens
and how its later turns carried the conversation, pass rates by category, latency, platform aborts, a *Why cases failed*
table (failed cases per reason) and each failure
grouped by reason; regressions against a baseline list their reasons, and the report lists what changed since the
baseline (for example ``agent `customer-assistant` v2 -> v3``). Runs recorded before reasons existed show `unrecorded`.
Agent reports count the tool calls beyond those expected. For a run with `--repetitions`, they count a turn as passed only
if every run passed, in the totals, categories and regressions alike; they add pass@1, pass@k, pass^k and the flaky turns,
and list a failure that recurs over a turn's runs once, for example `[2/3 runs]`. The cloud report adds the judge and
evaluators, verdict counts, a table of each evaluator's passes, failures, errors and turns it didn't apply to, the judge's
tokens (and in target mode the agent's), and *Judge vs. deterministic checks*: how often the two agree, and the turns
only one of them failed. For recorded transcripts it has *Judge vs. human grade* instead, which lists the transcripts
only the grader failed with the grade and the grader's comments. The ASSERT report adds what the run ran
against (from `provenance.json`, and what changed since a baseline that has one), each violation with the judge's
justification per dimension, and
the error for each case it couldn't score (for example the Responses API's error code and message).

## Unit tests and CI

```powershell
.\.venv\Scripts\python -m unittest discover -s tests   # offline: sample server, runners, scoring, validation
```

GitHub Actions (`.github\workflows\ci.yml`) runs the offline checks on pushes to `main`, pull requests and manual runs:
dependency install and `pip check`, a byte-compile of every source file, case validation and the unit tests, on Ubuntu
with Python 3.11 and 3.14 and on Windows with 3.14. Changes that touch only docs or Markdown skip it. `ci.yml` has no
Azure credentials and calls nothing live. Dependabot (`.github\dependabot.yml`) opens weekly PRs for the pinned Python
packages (grouping minor and patch bumps), the sample server's base image and the workflows' actions; CI checks each one.

`.github\workflows\live.yml` runs the sample tool tests and agent evals against the deployed toolbox and agent, then has
Foundry's evaluators judge the agent's replies, every day at 12:00 UTC and on demand. It signs in as a managed identity
through OIDC and puts the three reports in the job summary. Setup and limits: [docs/live-ci.md](docs/live-ci.md).
