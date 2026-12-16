---
name: generate-converter
description: Generate and verify a reusable Python data converter for a versioned input and output pair using registered sample evidence.
---

Use the requested input and output format versions and named rule. If there is a matching published converter, use it unless the user specifically asks for an update. Read only the explicitly supplied references. Keep registered input and output sample evidence distinct from unpaired live observations.

When invoked interactively in Codex, follow a strict 3-step confirmation flow before writing or publishing code (pause for user confirmation after each step):
1. **Step 1 — Field Inventory & Semantics**: Inspect registered samples, `schema.json`, fetch recipes, and authorized source repos, then print two complete tables listing EVERY input field and EVERY output field with type, sample value, and inferred meaning. Wait for the user to confirm or correct field meanings.
2. **Step 2 — Mapping Rules & Recommendations for Ambiguities**: Present (a) confirmed field-to-field mappings with exact transformation logic, and (b) every ambiguous mapping or target-only field along with your concrete recommended handling/default value. Wait for user confirmation.
3. **Step 3 — Complete Plan Sign-off → Generate, Verify & Publish**: Summarize the complete agreed conversion specification (contract, full field table, edge/null handling, and paired test evidence) and wait for final sign-off. Only after approval, run `data-translator generate INPUT@1 OUTPUT@1` (passing explicit references and paired examples), verify smoke + stability results with `preview` and `status`, and leave final publication approval to the user (unless `--auto-publish` was explicitly requested).

When invoked as a model provider, analyze the supplied JSON data rather than executing commands. Return the specified response. Set unused fields to empty values of their declared types.

- Return `sample` with `format` set to the exact input or output format when bounded additional observations can resolve a concrete gap.
- Return `needs_input` with focused `questions` when available observations cannot settle units, times, nulls, joins or field semantics. Ask for the distinguishing paired example.
- Return `candidate` with a readable snake_case `name` (prefer `<source>_2_<target>` with `.`/`-` replaced by `_` and `@1` omitted, e.g. `ddb_cffex_depth_2_rates_cffex_depth`), field-level `mapping`, a short `contract`, and Python source in `code`. Provide 0-based `pairs` for registered examples known to be paired. The framework adds all explicitly supplied paired examples as independent expected results. Each chosen pair must have a concrete basis in the supplied materials. Avoid relying on record order to establish relationships.

Export `convert(record)` taking one input mapping and returning either one output mapping (1-to-1), a `list` of output mappings (1-to-N expansion), or `None` (to filter out / drop the record), matching the paired examples. Top-level literal constants/lookup tables (e.g. `SIDE_MAP = {...}`) are allowed. Keep it deterministic, immutable (never mutate `record` in place), and stateless. Validate relevant input fields, types and any domain assumptions. Use Python standard-library transformations and keep I/O, network, subprocesses and callbacks outside this function. Do not copy real observations, credentials or sensitive values into persistent Python, mappings, contracts or questions.
