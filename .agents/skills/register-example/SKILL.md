---
name: register-example
description: Organize a data_translator inbox batch into registered sample formats. Use when the user submits disconnected sample data, fetch code, or instructions for sample intake.
---

Read the batch's `inbox/pending/<batch>/需求.md` before reviewing its `materials/`. Precedence is the current user instruction, this batch's requirements, then project defaults. Only read files in `references/` explicitly named by the user or this batch. Leave that directory user-managed.

Run `data-translator check-batch <batch>` before rebuilding code, requesting data or staging assets. If `check-batch` reports ANY duplicate (`matches`), record overlap (`record_overlap`), or structural similarity (`similar_formats`) on either the `input/` or `output/` side, STOP immediately and report directly to the user in clear Chinese: which file (`input/` or `output/`), which existing registered format ID and sample path matched, and the match type / field diff. Ask the user to choose whether to: (a) reuse the existing registered format directly (skip re-registering that side and reference the existing format ID in `conversion_pair`), (b) supplement that existing format (`supplement_existing`), or (c) register as a new format / allow record overlap (`allow_record_overlap: true`). Wait for the user's decision before proceeding.

Reconstruct each sample using the submitted records or actual responses. Preserve field names, types and structure. When two fragments cannot establish a full record, ask for the specific missing observation. Every published format needs a usable sample. A working fetch method is optional unless the batch asks for one.

When requested, combine the relevant snippets into an importable `fetch_data(**kwargs)` function that returns JSON-compatible mappings or yields records. Supply legitimate endpoint and query parameters from the batch. Use environment or the existing client for credentials. Keep query limits upstream whenever supported. Use fixtures only to test client logic. A verified fetch must actually return usable source records in the authorized environment.

Stage curated sample copies and ready-to-run fetch code inside `_prepared/` in the batch. Write the publication plan in `_prepared/plan.json` using the contract in the project README. Keep credentials and session objects out of both staged artifacts and the plan. Call `data-translator publish-batch <batch>`. Add `--verify-fetch` when the batch calls for real fetch verification and the source is ready. Set `require_fetch: true` in the plan for those batches. If the source cannot be reached or returns unusable data, report the concrete blocker and leave the batch pending. Successful publication includes all requested formats.
