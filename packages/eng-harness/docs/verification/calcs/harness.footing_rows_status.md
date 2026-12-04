# Verification record: harness.footing_rows_status

- Calc id: `harness.footing_rows_status`
- Version: 1
- Content hash: `6ca81d3aa92697e0819fbdd2c2ef59dc9593aa808e013ce3c4a8b05ba18d7b49` (from `calcs.lock.json`)
- Status: draft
- Method source: eng-harness spec 0010 §4.4.7 K1 to K3 and AC35
- Constants: cited calc version only. The method reads zero basis fields.

## Golden case

`tests/data/golden/footing/rows-status.json` runs through `tests/golden/footing/test_rows.py::test_golden_cases`. The extra record is empty. J1 is copied from `base` with its closure, family ratios and decision state intact. The fixture records its hand derivation.

## Other verification

The golden runner also checks the stored output kind, draft metadata, trace, provenance and completeness.

The CalcPort requires whole-record references of the declared kind. The trace records the references and the source selected for each requested id.

## Reviewer and date

Pending independent review and owner approval.
