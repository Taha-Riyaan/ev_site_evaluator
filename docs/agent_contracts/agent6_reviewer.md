# Agent 6 (Reviewer): Contract

2026-12-07 · Taha Riyaan (with John Lopes) · **v0.1.0, built and tested** (offline, and live with recheck and one full run: section 16). Decided with Taha 2026-12-06 to 12-07 (open points: section 14). 2026-12-07: Agent 5 now writes to this standard (Agent 5 contract §20); R-C1 in plain words (4.2, item 3). The names, paths and fields below match the code; what the build adjusted is in section 16.

This contract defines what Agent 6 receives, what it may change and what it returns, so it can be built without knowing how the other agents work inside.
- **System-wide rules:** `claude/EV_Siting_Design_Decisions.md` (protected, authoritative).
- **What it reviews:** Agent 5's `InterpretationResult` (`claude/agent_contracts/agent5_interpreter.md`; its intended scope for the Reviewer is in that contract's §3, "Future work").
- **Routing around it:** the Orchestrator contract (`claude/agent_contracts/agent1_orchestrator.md`); the changes it needs are in section 10 here.
- **Template:** Agent 4's structure (one LLM review with structured output, a runner, a prompt file, a scripted stand-in), **without** a layer of new code checks.

**Format.** Each field is listed with its name, type, whether it's required, its meaning and an example. Every field is meant to map one-to-one onto a Pydantic model.

---

## 1. Job

- **Does:** makes sure the response the user reads is **understandable and matches the data.**
  - **Readable:** clear to a technical reader with a low power-systems background. No unnecessary or meaningless verbosity, no confusing wording, no highly technical or AI-facing language.
  - **Correct in its wording:** numbers, directions, element names and counts in the text match the data.
- **Agent 5 is responsible for producing a clear, correct response.** Agent 6 catches the cases where Agent 5 partly failed at that. **Its default is to approve the response unchanged** (outcome B, section 5).
- **Doesn't:**
  - change the verdict, the confidence, the limiting factor, the rule results or any value (section 6)
  - re-judge the site, or re-run Agent 5's rule logic
  - polish text that is already clear and correct
  - add a second, simpler version of the response on top of the first. The response itself must be readable.

## 2. When it runs

- **Only when Agent 5 returns `status = ok`.** A rule-assigned verdict (Orchestrator §2.5, last resort) has no Agent 5 text to review, so Agent 6 doesn't run and no review notice is added for it.
- **A stopped or failed run** (any stop reason) never reaches Agent 6.
- **With load levels** (Orchestrator §2.12), each level is a complete normal run, so Agent 6 runs once per level.
- **At most twice per run:** a first pass, and a second pass after a major issue (section 5, C).

## 3. Input: `ReviewRequest`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `run_id` | text | yes | The run this belongs to | `20261108T171900Z_4fbe57` |
| `interpretation` | Agent 5's `InterpretationResult` | yes | The response to review. Its `status` must be `ok` | — |
| `grid_result` | Agent 3's `GridResult` | yes | The data the text is checked against | — |
| `check_result` | Agent 4's `CheckResult` | yes | Agent 4's warnings, which the response must mention (R-C1) | — |
| `station_profile` | `StationProfile` | yes | The station studied | DC fast, 4 × 150 kW, simultaneity 1.0 → 600 kW |
| `review_pass` | 1 or 2 | yes | 1 on the first review; 2 when reviewing Agent 5's reply after the review-driven reroute. **On pass 2, outcome C reroutes nothing** (section 5) | `1` |
| `llm_model` | text | no | A model override for this call. Without it, `AGENT6_LLM_MODEL` is used, then `FLOW_LLM_MODEL` | `anthropic:claude-sonnet-5-5` |

**Built by code before the LLM call:** `RelativeFacts` (`build_relative_facts` in `rubric.py`, the same object Agent 5 receives) and the `RequiredStatement` list with each statement's `must_cover` items (from `rubric.py`). Agent 6 reads Agent 5's rule results from `interpretation.rules_applied`; it doesn't re-check them.

**How the data gets here:** the node wrapper reads every input from its slot in the shared run state. Agent 6 never touches the run state.

**Settings (configuration, prefix `AGENT6_`):**
- **`AGENT6_LLM_MODEL`:** optional. Overrides `FLOW_LLM_MODEL` for this agent. No effort setting for now.
- **`AGENT6_MAX_ATTEMPTS`:** default 3, the same convention as Agents 3 and 5 (not a sourced number).

## 4. The standard it applies

### 4.1 The reader
- **A technical reader with a low power-systems background.** They know common electrical terms and units (e.g. pu, kV, kW, percent loading) without explanation. **Don't over-explain** what such a reader already knows.
- **Details are fine and wanted:** exact values, element names, counts. The response should still be useful at a technical level.

### 4.2 What counts as a problem worth an edit (outcome A)
Items 1–3 are `clarity` edits, item 4 is `factual`, and item 5 says which.

1. **Unnecessary or meaningless verbosity:** filler, repetition, the same fact stated several times across summaries and points.
2. **Confusing language:** sentences that are hard to follow, or that don't say plainly what happened and why it matters.
   - **Wording that clashes with the verdict** (e.g. "marginal" beside a bad verdict) is reworded to agree with it *(Taha, 2026-12-07, after the first live recheck)*.
   - **A voltage drop is written as a positive amount with a direction word** ("fell by 0.0212 pu"), not as a negative number ("deltas -0.0212 pu") *(Taha, 2026-12-07)*.
3. **Highly technical or AI-facing language** that the reader wouldn't follow:
   - internal labels and field names used as prose (e.g. `made_worse`, `RelativeFacts`, `violation_counts_by_level`)
   - **wording about the tool's internal steps** (e.g. "the checker", "review flag", "no warnings", a thermal "row", the violation "table"): rewritten in terms of what it means for the result, or removed if it adds nothing *(Taha, 2026-12-07)*. R-C1 still lists Agent 4's warnings, in plain words.
   - **internal rule and check IDs** (e.g. V-A1, C04, Q2): removed, keeping what they say in plain words
   - specialist terms used with no context
   - **Exception for R-C1** *(Taha, 2026-12-07)*: Agent 5's R-C1 covers each warning in plain words since 2026-12-07 (Agent 5 contract §20); the exception still removes any check ID Agent 5 writes, keeping each warning in plain words. This is not a lost `must_cover` item (item 4).
4. **Small factual slips in the wording,** when the reasoning and the verdict are unaffected:
   - a direction word that doesn't match the data (e.g. "taps rose" when four rose and two fell)
   - a number, element name or count copied wrongly
   - **a calculated number:** any number in a sentence that isn't a data value (at most rounded, or its magnitude) is a sum, count, difference or ratio Agent 5 worked out. It's replaced with the data values it came from, e.g. "82 thermal violations" becomes "21 new and 61 made worse" *(Taha, 2026-12-07)*
   - a "from X" value that isn't the element's own baseline value
   - a point in the wrong section. **A point about unchanged pre-existing violations (F-A5) always belongs in RELATIVE: it's moved every time it's under OVERALL** *(Taha, 2026-12-07)*
   - **a wrong reason for the verdict or the confidence:** any reason the response gives must match `rules_applied` (e.g. if only the placeholder line ratings, C-1, ruled out high confidence, "the assumed transformer specs keep confidence limited" is wrong) *(Taha, 2026-12-07)*
   - a phrase that blames the charger for a pre-existing problem, when the argument for the verdict doesn't depend on it
   - a reworded required statement that has lost one of its `must_cover` items
5. **Removing a point** (section 6), in two cases only:
   - **clearly incorrect:** a `factual` edit. If the argument for the verdict rests on the incorrect point, it's a major issue (4.4) instead.
   - **only describes the tool's internal steps** and says nothing about the site (e.g. "the result checker found the numbers plausible"): a `clarity` edit *(Taha, 2026-12-07, after the third live recheck)*.
   - **Never for length:** a correct but redundant point is shortened, not removed.

**Not a problem:** a style Agent 6 would have written differently, length that carries real detail, or technical terms the reader is assumed to know. These are approved as they are.

**Reference ranges are not invented facts** *(Taha, 2026-12-07)*. Agent 5 judges severity (F-A7) against reference tiers from its own prompt: for voltage, ANSI C84.1 Range B for service above 600 V, where 1.05 to 1.058 pu is the "tolerable, but not for long" zone (Pacific Power handbook, quoting C84.1); for thermal, over the normal rating but under the emergency rating is less severe than over both. Agent 6's prompt carries the same tiers. A statement that applies one correctly stays; only a tier applied wrongly is a factual slip.

### 4.3 Numbers in the text
- **Agent 5's rule still applies:** numbers in sentences are data values, at most rounded (Agent 5 contract §8).
- **Two different cases** *(Taha, 2026-12-07, after the third live recheck)*:
  - **A data value rounded more coarsely is fine and is not an edit:** "about 148%" or "near 148%" for 148.42% is the data value, rounded.
  - **An approximate figure that isn't a data value** (one worked out from data values) is allowed in Agent 6's edits **only with the data value it came from beside it**, e.g. "about 8% below normal voltage (0.9158 pu)". Without it, it's a calculated number (4.2, item 4). Values the reader already understands need no conversion (e.g. 1.0 pu).
- **Rounding is done by code, not by Agent 6** *(Taha, 2026-12-07)*: when the Orchestrator builds the final output, `agent1/rounding.py` rounds the numbers in the delivered response's sentences (Orchestrator §4.6). Agent 6 doesn't spend edits on long numbers.
- **Not checked by code** in Agent 6's own run (as for Agent 5's sentence numbers). The recheck reports any sentence number that isn't a data value, even rounded or with its sign dropped.

### 4.4 What counts as a major issue (outcome C)
The response is **wrong in substance**, so the argument for the verdict doesn't hold as written and can't be fixed by rewording. For example:
- the argument for the verdict rests on something the data doesn't show (an unsupported cause, an invented fact)
- the RELATIVE argument is built on pre-existing problems the charger didn't cause or worsen
- the summaries contradict the verdict, the limiting factor or each other
- the limiting factor's description contradicts the data

C is for real failures only. If Agent 5 is working as designed, C should be rare.

## 5. Outcomes

| Outcome | When | What happens |
|---|---|---|
| **B: approved** (default) | The response is clear and correct | The response goes to the user unchanged |
| **A: edited** | One or more problems from 4.2 | Agent 6 changes only the parts with problems (section 6). The edited response goes to the user |
| **C: major issue** | A problem from 4.4 | **Pass 1:** returned to the Orchestrator with a reason. The Orchestrator reroutes to Agent 5 once, with the reason as guidance, then Agent 6 reviews the new reply (pass 2). **Pass 2:** no reroute. The reply goes to the user with the notice `review_flagged_issue` (section 10) |

- **On pass 2, A and B work as on pass 1.**
- **A and C don't combine:** a C carries no edits. On pass 2, a C reply goes out as Agent 5 wrote it, with the notice.

## 6. What Agent 6 may change

| Field of `InterpretationResult` | Editable | Notes |
|---|---|---|
| `summary`, `relative_summary` | yes | |
| `points[i].text` | yes | |
| `points[i].section` | yes | For a point in the wrong section (4.2, item 4) |
| `points[i].in_summary` | yes | Only to keep it true after a summary edit |
| `limiting_factor.description` | yes | |
| `required_statements[<id>].text` | yes | Must still cover every `must_cover` item |
| `verdict`, `confidence` | **locked** | Agent 5's rule-checked choice |
| `limiting_factor.element`, `.kind`, `.value` | **locked** | |
| `points[i].kind`, `.values`, `.factor_id` | **locked** | |
| `rules_applied`, `allowed_verdicts`, `allowed_confidence` | **locked** | Filled in by code |
| Removing a point | **only when clearly incorrect, or when it only describes the tool's internal steps** (4.2, item 5) | Never for length. No points are added |
| Everything else (`status`, `attempts`, `guidance_used`, `llm_model`, `contract_version`, `followup_request`, `failure`) | **locked** | Agent 5's bookkeeping |

**Locking is built into the output:** the LLM submits a list of edits to named editable fields (section 7), and code applies them to a copy of Agent 5's result. It can't write to a locked field.

## 7. The LLM's structured output: `ReviewSubmission`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `outcome` | one of `approved` / `edited` / `major_issue` | yes | B, A or C | `edited` |
| `edits` | list of `Edit` | when `edited` | One entry per changed field. Empty for `approved` and `major_issue` | — |
| `issue` | `MajorIssue`, or empty | when `major_issue` | Why the response is wrong in substance | — |

**`Edit`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `field` | text | yes | The editable field (section 6): `summary`, `relative_summary`, `points[<index>].text`, `points[<index>].section`, `points[<index>].in_summary`, `points[<index>].remove`, `limiting_factor.description`, `required_statements[<statement_id>].text`. **Indices refer to Agent 5's original list;** code applies removals last | `summary` |
| `new_value` | text | yes | The replacement, as text for every field (strict structured output has no union types): the full text; `overall` / `relative` for `.section`; `true` / `false` for `.in_summary`; `true` for `.remove`. Code checks that it fits the field (section 8) | `Four regulators tapped up and two tapped down...` |
| `kind` | one of `clarity` / `factual` | yes | 4.2 items 1–3 `clarity`, item 4 `factual`; item 5 says which | `factual` |
| `reason` | text | yes | One line. **For the run folder only; never shown to the user** | `summary said the taps rose; reg2a and reg3c went down` |

**`MajorIssue`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `reason` | text | yes | One or two lines naming what is wrong, pointing only to data already in the input. **It becomes Agent 5's `guidance`**, so the Orchestrator's guidance rules apply: no new facts or numbers (Orchestrator §2.5, guardrails) | `The relative summary argues bad from the 193 baseline undervoltages, which are unchanged; the new undervoltages at service level are not mentioned.` |

## 8. Code checks on each submission (errors go back to the LLM; all problems reported in one message)

No new review checks: Agent 6's judgement is the LLM's. These only keep the output well-formed and keep Agent 5's guarantees true after an edit.
1. **The outcome and its fields agree:** `edited` has at least one edit; `approved` and `major_issue` have none; `major_issue` has an `issue`. **As built, also:** `approved` and `edited` carry no `issue`.
2. **Every edit names an editable field that exists** (a valid point index, a `statement_id` in the response). At most one edit per field. **As built, also:**
   - the value fits its field (`overall` / `relative`, `true` / `false`, `true` for a removal);
   - a point's text or the limiting factor's description isn't blank (Agent 5's checks don't cover those);
   - no edit to the limiting factor's description when there is no limiting factor;
   - the error message says whether a field is locked or unknown.
3. **The edited response passes Agent 5's checks 1–10** (`agent5/checks.py`), run unchanged on the edited copy. In practice this catches a required statement emptied or dropped, an emptied summary, or a removal that leaves no point (check 6) or no RELATIVE point (check 9).

**If all attempts fail:**
- **Pass 1:** the Orchestrator reroutes to Agent 5 once, as for **C**, with a code-template note: "Agent 6 could not produce a valid review of this response; write it again, clearly and checked against the data." Unlike C, no review found an issue, so if that reroute fails, or a limit is already used, the notice is `review_unavailable`, not `review_flagged_issue` (section 10).
- **Pass 2:** the reply goes to the user as Agent 5 wrote it, with the notice `review_unavailable`.
- **The same applies when every attempt failed because of the service** (API, rate limit, network) *(confirmed by Taha, 2026-12-07)*.

## 9. Output: `ReviewResult`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `status` | one of `approved` / `edited` / `major_issue` / `failed` | yes | The outcome; `failed` after all attempts fail | `edited` |
| `interpretation` | `InterpretationResult` | when `approved` or `edited` | **The response that goes to the user.** Agent 5's result when approved; the edited copy when edited | — |
| `edits` | list of `Edit` | yes (may be empty) | The edits applied, with reasons. **Run folder only** | — |
| `issue` | `MajorIssue`, or empty | when `major_issue` | — | — |
| `review_pass` | 1 or 2 | yes | From the request | `1` |
| `attempts` | whole number | yes | Counted by code | `1` |
| `failure_type` | one of `service` / `output`, or empty | when `failed` | As for Agent 5: `service` only if every attempt failed with a service error | empty |
| `attempt_errors` | list of text | when `failed` | The error from each attempt, in order | — |
| `llm_model` | text | yes | The model actually used | `anthropic:claude-sonnet-5-5` |
| `reviewer_version` | text | yes | Contract and code version | `0.1.0` |

**What the user sees:** only `interpretation` (inside the `FinalOutput`, section 10) and, where one applies, a notice. The edits, reasons and Agent 5's original are kept in the run folder (section 12) and never shown.

## 10. Orchestrator changes

- **Normal path:** intake → Agent 3 → Agent 4 → Agent 5 → **Agent 6** → the final output (§2.3).
- **`RunState.review`:** holds the `ReviewResult` (no longer "always empty").
- **New routing rules** (§2.4):

| Outcome | Route (rule ID as built) |
|---|---|
| Agent 5 `ok` | On to Agent 6, pass 1 (`R-A5-OK`) |
| Agent 6 `approved` / `edited` (either pass) | The final output, with `ReviewResult.interpretation` (`R-A6-APPROVED`, `R-A6-EDITED`) |
| Agent 6 `major_issue`, **pass 1** | Back to Agent 5 once, with `guidance` = the issue's reason, then Agent 6, pass 2 (`R-A6-ISSUE-PASS1`). Past a limit: the pass-1 response + `review_flagged_issue` |
| Agent 6 `failed`, **pass 1** | Back to Agent 5 once, with the template note in section 8, then Agent 6, pass 2 (`R-A6-FAILED-PASS1`). Past a limit: the pass-1 response + `review_unavailable` |
| Agent 6 `major_issue`, **pass 2** | The final output with Agent 5's reply and the notice `review_flagged_issue` (`R-A6-ISSUE-PASS2`) |
| Agent 6 `failed`, **pass 2** | The final output with Agent 5's reply and the notice `review_unavailable` (`R-A6-FAILED-PASS2`) |
| The review-driven reroute to Agent 5 fails, after a **major issue** | The pass-1 response + `review_flagged_issue`. No escalation, no further reroutes (`R-A5-REVIEW-RERUN-FAILED`) |
| The review-driven reroute to Agent 5 fails, after a **failed review** | The pass-1 response + `review_unavailable` (`R-A5-REVIEW-RERUN-FAILED-NO-REVIEW`) |

- **`review_flagged_issue` only follows a real major issue;** a failed review always gives `review_unavailable` *(Taha, 2026-12-07)*.
- **Limit:** **one review-driven reroute to Agent 5 per run.** It counts against the existing limit on reroutes to Agent 5 (2) and the total reroutes (3) (§2.6). Worst case: Agent 5 twice and Agent 6 twice, each with its own attempts.
- **Past a limit, the run delivers instead of stopping:** if the Agent 5 limit or the total is already used, the pass-1 response goes to the user with its notice. The routing rule's new field **`on_limit_notice`** says which notice; another new field, **`notice`**, is the notice a rule adds when it ends the run.
- **The number check on the major issue's reason** (§2.7, guardrail 2), against Agent 5's whole input including `RelativeFacts`:
  - a number passes if it equals a data value or its magnitude (sign dropped), exactly or rounded to the digits shown;
  - digits inside identifiers don't count: agent names ("Agent 4"), rule and check IDs (V-A1, C04, Q2), and element or node names in the input;
  - a reason with any other number is dropped, and the reroute to Agent 5 goes ahead without guidance (the route says so);
  - the template note for a failed review isn't checked (its "Agent 6" would read as an invented 6), as for the Orchestrator's own templates.
- **If the review-driven reroute to Agent 5 fails** (all its attempts): the pass-1 response goes to the user with the notice above. No escalation, no further reroutes *(Taha, 2026-12-07)*. Nothing in the output says which review it came from.
- **Clearing** (§2.8): the reroute to Agent 5 clears the `review` slot. The pass-1 response is kept in `RunState.flagged_interpretation`, outside the cleared slots; the pass-1 review stays on disk.
- **New `RunState` fields:** `review_pass` (1 or 2), `flagged_interpretation`, `review_notice`.
- **`FinalOutput`** (§4.6):
  - `interpretation` is the **delivered** response: Agent 6's approved or edited one, the flagged pass-1 response, or Agent 5's reply with a notice. **Code rounds the numbers in its sentences** (`agent1/rounding.py`, Orchestrator §4.6).
  - **Notices:** `not_reviewed` is **removed**; two are added *(confirmed by Taha, 2026-12-07)*:
    - `review_flagged_issue`: "An automatic review found a problem with this explanation that could not be fixed. The verdict follows the rules, but check the explanation against the results."
    - `review_unavailable`: "The explanation could not be reviewed automatically."
  - The review notice comes first in `notices`.
- **`HistoryEntry.agent`** already allows `agent6`. Its `note` gives the edits (field and kind), the issue's reason, or the failure type.

## 11. Worked examples

**IEEE 123-bus, 600 kW at bus 60** (`ok_600`; Agent 5's live recheck: good, limited, no limiting factor, all checks passed first time)
- **Expected:** **B**, unless the text is unclear. A response that states the clean voltage, the charger-bus drops and the placeholder thermal context in plain terms is approved as is.

**IEEE 123-bus, 3 MW at bus 60** (Agent 5 live recheck `20261109T113554Z_be7fe3`, contract §15)
- Agent 5's summary said the regulator taps "rose"; four rose (reg1a, reg4a, reg4b, reg4c) and two went down (reg2a, reg3c).
- **Expected:** **A**, one `factual` edit to `summary`, e.g. "Four regulators tapped up and two tapped down". Verdict, confidence and limiting factor (`150r.2`, `1.0562380800731714`) unchanged.
- *(This run used the old `ok_3000` fixture, replaced by `ok_2400` on 2026-11-30; it's kept here as the real example of the slip.)*

**IEEE 8500-node, as modelled** (`_L100` / `20261123T071035Z_9a1a73`; bad, high; limiting factor `sx2748781a.1`, 0.9157734695299958 pu)
- **To check in the review:** the limiting factor's description says it fell "from 0.9256 pu", which is also the feeder's baseline minimum (overview §2, finding 3). If 0.9256 isn't that node's own baseline value, it's a `factual` edit (A).
- **Readability:** a response listing 139 new undervoltages, 188 made worse and 21 new thermal violations should give the counts and the worst cases plainly. A response that walks through long lists of elements is a `clarity` edit (A).

**Major issue (illustrative, not from a real run)**
- A RELATIVE summary for a bad verdict that argues from the unchanged baseline violations and never mentions the new ones → **C** on pass 1; the Orchestrator reroutes to Agent 5 with the reason as guidance.

## 12. Tracing

- **The run folder:** `runs/<run_id>/agent6/transcript.jsonl`, holding the input summary, every prompt and reply, every check result, Agent 5's original response, the edits with their reasons and the final response.
- **Pass 2:** `agent6/attempt_2/`, following the Orchestrator's `attempt_N/` convention, so nothing is overwritten.

## 13. Testing plan

- **Fixtures:** `ok_600` and `ok_2400`, with Agent 5 results from its stand-in. Add Agent 5 results with planted problems: a wrong direction word, a wrongly copied number, a point in the wrong section, a verbose summary, a required statement missing a `must_cover` item.
- **The LLM layer:** a scripted stand-in, as for Agents 4 and 5:
  - approve (B); edit for clarity (A); edit for a factual slip (A)
  - an edit to a locked or unknown field → rejected, then fixed
  - an edit that empties a required statement → rejected by Agent 5's check 5, then fixed
  - `major_issue` on pass 1 → reroute to Agent 5 with guidance → pass 2 approves
  - `major_issue` on pass 2 → notice `review_flagged_issue`
  - all attempts fail, on pass 1 (→ reroute to Agent 5) and on pass 2 (→ `review_unavailable`); service failures
- **The Orchestrator:** every new route in section 10 through the graph with stand-ins; the limit; clearing; the notices; `not_reviewed` gone.
- **Live (cents):** `python -m agent1.recheck` runs Agent 6 (pass 1) after Agents 4–5 on a saved run's `GridResult`. Run on `ok_600`, `ok_2400` and the 8500 as-modelled run (section 16).
- **Cost (measured):** Agent 6 costs about $0.04–0.06 per call on the 123-bus and $0.14–0.16 on the 8500, about the same as Agent 5. It rises a little with the number of edits, since each edit restates the whole field. On the 8500, passing counts plus worst-10 tables instead of full violation lists (overview §7.3) would lower it, as for Agents 4 and 5.

## 14. Open points

**Decided (Taha, 2026-12-07):**
- service failures are handled like other failures (section 8)
- a clearly incorrect point is removed (4.2, item 5); moving a point between sections is allowed
- the notice wording (section 10)
- if the review-driven reroute to Agent 5 fails, the first-reviewed response goes out with `review_flagged_issue` (section 10)
- internal rule and check IDs are removed from the text, keeping what they say (4.2, item 3), **including in R-C1, as an exception for Agent 6;** Agent 5's R-C1 now lists warnings in plain words (Agent 5 contract §20)
- **Done 2026-12-07: Agent 5 prompt v0.4.0** (Agent 5 contract §20): the reader standard, no internal IDs, approximate figures beside exact values

**Decided at build time and after the live rechecks (Taha, 2026-12-07):**
- `Edit.new_value` is text for every field; code checks it against the field (sections 7, 8)
- the pass-1 response is kept in `RunState.flagged_interpretation`; new state fields `review_pass` and `review_notice` (section 10)
- `review_flagged_issue` only follows a real major issue; a failed review gives `review_unavailable`, also when the reroute fails or a limit is used (section 10)
- past a limit the run delivers with a notice instead of stopping (`on_limit_notice`, section 10)
- the reason's number check: rounded values and magnitudes pass; identifier digits don't count; the template note isn't checked (section 10)
- numbers in the delivered response's sentences are rounded by code, not by Agent 6 (4.3)
- the prompt rules added after the live rechecks (4.2, 4.3): F-A5 points always RELATIVE, calculated numbers replaced, internal-steps wording rewritten or removed, no wording that clashes with the verdict, drops written as positive amounts, reasons for the verdict and confidence match `rules_applied`, reference tiers kept, coarse rounding of a data value is fine, internal-steps-only points removed as clarity
- the recheck runs Agent 6 as a first review only (no review-driven reroute)

**Still open:**
1. **Input size on the 8500:** Agent 6 gets the same data as Agent 5 for now.
2. **Factor tags are locked:** Agent 6 can't fix a wrong `factor_id` (live: a placeholder-rating caveat tagged F-A7 instead of C-1; a made-worse point tagged F-A5). The tags show in the CLI output. Options: hide them from the user, or let Agent 6 change them.
3. **Not yet seen live:** wording that clashes with the verdict. The other added rules have each been used at least once live.
4. **Code rounding doesn't cover** hyphen ranges ("0.92-0.94 pu") or lists separated by ";".
5. **A rounded value can read as a limit:** e.g. a baseline maximum of 1.04996 pu written as "1.0500" (Agent 5's wording) reads as exactly at the 1.05 limit.

## 15. What this replaces

- **Agent 5 contract §3, "Future work":** the Reviewer's checks listed there are covered by 4.2 (direction words, sections vs factor IDs, blaming the charger, reworded statements, numbers) and 4.4 (unsupported causes in the argument). Agent 6 reads Agent 5's rule results; it doesn't re-check them.
- **Orchestrator contract §2.3:** "The Reviewer (Agent 6) is skipped until it's built", and the `not_reviewed` notice.

## 16. Build notes (2026-12-07)

- **Code:** `agent6/`: `models.py`, `settings.py`, `checks.py` (the edit checks and applying edits), `runner.py`, `REVIEW_PROMPT.md` (v0.1.0), `testing/` (the stand-in `ScriptedResponseReviewer`, `planted.py`, tests). Version 0.1.0.
- **Wiring:** `agent1/` (routing, nodes, graph, agents, escalation, final output, recheck), `state.py`, the web form's notice list. `agent1/rounding.py` rounds the delivered response's numbers.
- **Adjustments to this contract:**
  - the code checks are in `agent6/checks.py`;
  - the stand-in is `ScriptedResponseReviewer` (`ScriptedReviewer` is Agent 4's);
  - Agent 6 imports a few helpers from `agent5/runner.py` without changing Agent 5;
  - the review-driven reroute to Agent 5 is counted like any other.
- **Transcript** (`agent6/transcript.jsonl`; pass 2 in `agent6/attempt_2/`): the request, Agent 5's original response, the rule evaluation, `RelativeFacts`, every prompt, reply and check result, the edits (field, kind, reason, old and new value) and the result.
- **The recheck** (`python -m agent1.recheck`) runs Agent 6 as a first review after Agents 4 and 5. It prints each edit (field, kind, reason, old → new), any issue, the numbers code rounded in the final response, and any sentence number not found in the data (even rounded, or with its sign dropped).
- **Tests:** 835 offline tests pass. Ten planted problems that Agent 5's checks accept and one edit fixes:
  - wrong direction word, wrongly copied number, wrong section, verbose summary, check ID in R-C1, statement missing a `must_cover` item (the original six);
  - F-A5 point in OVERALL, calculated sum, wrong confidence reason, negative drop with a reference tier.
  - Separate tests: an internal-steps-only point removed as clarity; "about 179%" approved unchanged.
  - The stand-in checklist is 75/75; stand-in pipeline runs complete, plain and with `--load-levels standard`.
- **Live (all with Claude Sonnet 5.5):**

| Run | Agent 6 | Edits | Agent 6 cost | Total |
|---|---|---|---|---|
| Recheck `ok_600` | approved | — | $0.04 | $0.13 |
| Recheck `ok_2400` (1st) | edited | a calculated "about 0.001 pu" replaced | $0.05 | $0.14 |
| Recheck 8500 (1st) | edited | an F-A5 point moved to RELATIVE | $0.14 | $0.41 |
| Recheck `ok_2400` (2nd) | edited | rounding, a field name, internal wording | $0.06 | $0.15 |
| Recheck 8500 (2nd) | edited | 4: an approximate figure; F-A5 moved; an internal-steps point rewritten; and the "tolerable" tier wrongly removed (fixed in the prompt since) | $0.15 | $0.42 |
| Recheck 8500 (3rd) | edited | 4: internal wording; a drop as a negative number; F-A5 moved; internal-steps point removed | $0.16 | $0.43 |
| Recheck 8500 (4th) | edited | 2: F-A5 moved; "thermal row". Code rounded 4 numbers | $0.14 | $0.41 |
| Full run, bus 60, 600 kW DC fast (`20261207T130401Z_364161`) | edited | 4: a calculated "8 thermal violations"; "thermal rows"; a wrong "not caused by the site"; a wrong confidence reason | $0.06 | $0.27 |
| Recheck `ok_2400` (3rd; Agent 5 prompt v0.4.0) | approved | — | $0.05 | $0.14 |
| Recheck 8500 (5th; Agent 5 prompt v0.4.0) | approved | — | $0.14 | $0.43 |

**Live full runs after Agent 5 prompt v0.4.0** (2026-12-07 to 2026-12-18, Claude Sonnet 5.5; from each run's `history.json` and Agent 6 transcript):

| Run | Agent 6 | Edits |
|---|---|---|
| `20261207T140310Z_6f9fec` | edited | 1: a calculated "59 line thermal violations" (52 made worse + 7 unchanged), replaced with the counts |
| `20261212T235340Z_2bdef5` | edited | 1: the same calculated 59, and wording that hid that all 14 overvoltages were new |
| `20261215T012748Z_3486f5` | edited | 1: the same calculated 59 |
| `20261216T233421Z_959567` | approved | — |
| `20261217T182814Z_911fd9` | approved | — |
| `20261218T225410Z_139ad7` | approved | — |
| `20261218T230755Z_2f8d1f_L040` (load level 0.4) | approved | — |
| `20261218T230755Z_2f8d1f_L070` (load level 0.7) | edited | 1: voltage drops written as negative numbers in R-C1 |
| `20261218T230755Z_2f8d1f_L100` (as modelled) | edited | 1: said all baseline violations stayed, but the 5 baseline overvoltages were resolved |

- **Before v0.4.0:** 7 of 8 live reviews edited, 2–4 edits each. **After:** 6 of 11 approved (the 2 rechecks above and 4 full runs); the other 5 needed one edit each.
- **The calculated-count slip recurs** (three runs wrote 59 for 52 + 7); Agent 6 caught it every time.
