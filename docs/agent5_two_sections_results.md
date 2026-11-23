# Agent 5 two-section end-to-end verification

## Free checks

- **Tests:** 478 passed, 88 skipped, 566 collected total (`.venv\Scripts\python.exe -m pytest -q`). The earlier baseline was 553 tests.
- **Saved 123-bus recheck:** `20261109T180424Z_5a1fd0` with `--standin` completed as good / limited. Output included OVERALL and RELATIVE. Its Agent 5 transcript contains a `relative_facts` entry alongside `rule_evaluation`.
- **UI Test mode:** started `python -m uvicorn back_end.main:app`, submitted bus 60 with 4 x 150 kW and Test mode enabled. The API response was completed and its full-result JSON contained `interpretation.relative_summary`. The server was stopped after verification.

## Approved live rechecks

### a. Frozen `ok_600`

- **Result:** good, limited; no limiting factor.
- **Checks:** Agent 5 accepted the response on attempt 1.
- **Unmatched sentence number:** `0.0094` in `relative_summary`. The reported largest-drop fact is signed (`delta_pu=-0.009378603933761775`); the prose gives its positive magnitude, which the recheck number scan does not find in the data.
- **Baseline attribution:** no misattribution found. The prose says there were zero voltage violations before and after the charger.
- **Cost:** Agent 4 $0.0165; Agent 5 $0.0517; total **$0.0683**.

### b. Frozen `ok_3000`

- **Result:** bad, limited; limiting factor `150r.2` overvoltage at `1.0562380800731714`.
- **Checks:** Agent 5 accepted the response on attempt 1.
- **Unmatched sentence number:** `1.058` in `summary` (the stated reference-tier boundary is not a value from the run data).
- **Baseline attribution:** no misattribution found. The prose correctly states that no voltage violations existed in baseline and identifies the with-charger overvoltages as new.
- **Cost:** Agent 4 $0.0275; Agent 5 $0.0586; total **$0.0861**.

### c. 8500 as-modelled child `_L100`

- **Status:** not run. The specified parent directory `runs/20261122T182118Z_1a033f/` is absent from this workspace, and no matching run or 8500 fixture was found here. No live call was made for this case.
- **Expected facts to verify when the source is available:** bad verdict; relative summary centred on 139 new undervoltages and 188 made-worse violations; R-B5 fires for the baseline violations.
- **Cost:** none.
