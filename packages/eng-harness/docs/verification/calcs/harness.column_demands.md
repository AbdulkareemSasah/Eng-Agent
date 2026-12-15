# harness.column_demands

- Calc id, version and content hash: `harness.column_demands` v3; the hash is the entry in `src/eng_harness/calcs/calcs.lock.json` (`4320066799b53e11433bca89cc044144098baf423d04b239face251482aced4b`; any later change to the calc or to a module it imports changes it and the owner re-verifies). Version 3 (plan 0013 T12) accepts a stale revision only on the layouts and combinations engineer answers, which do not depend on the model revision (the workflow reads them once and reuses them every cycle, Q24); `sections` and `materials` are model reads and must come from the current model revision (the workflow passes the read taken after the cycle's analysis); outputs for version 2 inputs are unchanged (golden diff report: none)
- Status: draft (bootstrap mode, ADR-0028 section 4; owner approval awaited, spec 0013 CW-G12)
- Method source: eng-harness spec 0013 section 4.4.2 (rules E1 to E8; E1 to E6 from version 1 with amendment B-578, owner answer 2026-11-19, and amendment B-596 / OQ-Q98 for the E3 M2-only exception; E7 and E8 from version 2, amendment B-649, owner answer OQ-Q108 of 2026-11-29, spec Q21), acceptance criteria AC6 and AC7; basis fields `materials.concrete_fc_MPa`, `materials.rebar_fy_MPa`, `columns.effective_length_factor_ratio`, `limits.ratio_limit_ratio` validated present, confirmed, finite and positive, and `limits.ratio_limit_ratio` at most the contract `Verdict.ratio_limit` default (04-tool-contract §5.1; same source as `structural_codes.inputs.CheckInputs.ratio_limit`), before emitting `{"$ref": "<basis id>#/fields/<path>/value"}` references.
- Constants: `ZERO` (0, Geometry: a bar area or cover distance is positive), `TWO` (`c_half = 2`, Geometry: two opposite faces per direction `b` and `h`, AF CS S1), `FOUR` (`c_corner = 4`, Geometry: four corner bars counted twice in `2*n_bars_b + 2*n_bars_h`, AF CS S1), `VERSION` (2, calc version); no engineering constant. The gap label `CW-G1` is a label, not a number.
- Input `materials` (`model.materials/1`, the same read as `sections`): a column's material type is read from it (E7). Its values other than the type are not read by this calc.
- Owner C items named by this verification record (spec 0013 §4.4.2, contract G-3, CW-G1, CW-G5, CW-G9 to CW-G11):
  1. Axial sign conversion `Pu_kN = -P_kN` (`host_local/1`: host axial tension positive; check axial compression positive; local test 3, CW-G10).
  2. Bending axis mapping for symmetric rectangular sections (`b_mm == h_mm` and `n_bars_b == n_bars_h`): `Mu_kNm = |M3_kNm|`, `Mu_other_kNm = |M2_kNm|`, except when `|M3_kNm|` is 0 and `|M2_kNm|` is non-zero, then `Mu_kNm = |M2_kNm|` and `Mu_other_kNm` is 0 (amendment B-596 / OQ-Q98; biaxial both-nonzero stays `Mu=|M3|`, `Mu_other=|M2|` and the check answers `NEEDS_ENGINEER`); all other rectangular sections are marked `not_checked` `AXES_UNDECLARED` (`CW-G9`) until spec 0002 declares the local-axis mapping (local test 3).
  3. Unsupported length `lu_mm = length_mm` from `harness.column_selection/1` (centreline end-to-end distance, not less than clear height per ACI 318-14 6.2.3, safe side for `SHORT_COLUMN`; `CW-G11`).
  4. Total longitudinal reinforcement `Ast_mm2 = A_bar_mm2 * (2*n_bars_b + 2*n_bars_h - 4)` from `ColumnLayoutRequest` (`CW-G2`, AF CS S1) and `Ag_mm2 = b_mm * h_mm` from `model.sections/1`.
  5. **E7 (version 2): material split.** A column whose material type is not `concrete` (`steel`, `rebar`, `other`) is `host_only` (`MATERIAL_NOT_CONCRETE`) and gets no item and no `not_checked` entry, whatever its shape, layout or forces. Its review status comes from its host verdict alone (`CW-G5`: no steel code check). The owner confirms that the host verdict is the only check of non-concrete columns, and that a material name missing from `model.materials/1` is refused (`INVALID_ARGUMENT`, field `materials`) rather than treated as concrete.
  6. **E8 (version 2): host verdict gap.** Every concrete column, whatever its shape, layout or forces, gets one `not_checked` entry `host_design_verdict` with gap `CW-G1`, so the review shows it `NEEDS_ENGINEER` until the host returns a concrete column design. The owner confirms this safe-side mechanism (spec Q19, Q21) and that its gap label is `CW-G1`.

## Golden diff report (version 2, spec 0003 section 4.2, process/10 section 5)

Golden cases: `tests/data/golden/column_design/column-demands-*.json`. Every case gains the input `materials` and the expected `host_only` (`[]` when no column is host-only). Items, E3 to E5 trace steps and the basis are unchanged in every case; only `not_checked` changes, and `host_only` is new.

| Case | Old `not_checked` (version 1) | New `not_checked` (version 2) | `host_only` | Why (rule) |
|---|---|---|---|---|
| `column-demands-biaxial` | `[]` | `C1 host_design_verdict` | `[]` | E8: C1 is concrete |
| `column-demands-compression-tension` | `[]` | `C1 host_design_verdict` | `[]` | E8 |
| `column-demands-layout-bar-area` | `[]` | `C1 host_design_verdict` | `[]` | E8 |
| `column-demands-square-uniaxial` | `[]` | `C1 host_design_verdict` | `[]` | E8 |
| `column-demands-square-unequal-bars` | `C1 AXES_UNDECLARED` | `C1 AXES_UNDECLARED`, `C1 host_design_verdict` | `[]` | E8 |
| `column-demands-reinforcement-limits-per-column` | `C2 AXES_UNDECLARED` | `C1 host_design_verdict`; `C2 AXES_UNDECLARED`, `C2 host_design_verdict` | `[]` | E8 |
| `column-demands-not-checked` | `C1 FORCES_MISSING`, `C1 SHAPE_NOT_CHECKED`, `C2 FORCES_MISSING`, `C2 SHAPE_NOT_CHECKED`, `C3 FORCES_MISSING`, `C3 LAYOUT_MISSING`, `C4 FORCES_MISSING`, `C5 AXES_UNDECLARED` | `C1 FORCES_MISSING`, `C1 SHAPE_NOT_CHECKED`, `C1 host_design_verdict`, `C4 FORCES_MISSING`, `C4 host_design_verdict`, `C5 AXES_UNDECLARED`, `C5 host_design_verdict` | `C2` (`steel`), `C3` (`steel`) | E7: C2 (W1, `other` shape, S355) and C3 (TUBE, S355) move to `host_only` and lose their former entries; E8 for C1, C4, C5 |
| `column-demands-material-split` (new) | n/a | `C4 host_design_verdict` | `C1` (`steel`), `C2` (`steel`), `C3` (`other`) | E7 and E8; C3 carries a spiral layout answer that E7 ignores (no refusal) |

Hand-derived values of the new and changed cases are written in each file's `derivation` field. Expected values were derived from E7 and E8, not from running the calc.

## Golden cases (`tests/data/golden/column_design/`)

Every case is synthetic and its hand derivation is written in the file; expected values are derived by hand from E1 to E8, never from running the code. Fixed basis result id `res_01KCD000000000000000000006` makes basis reference objects deterministic; the materials record is `res_01KCD000000000000000000007`. The material values other than the type are placeholders that the calc does not read.

| File | Method rule | Hand derivation (summary) |
|---|---|---|
| `column-demands-compression-tension` | §4.4.2 E3, E8 | `C1` (`C50`: `500x500`, `3x3`, `A_bar=500`, `Ag=250000`, `Ast=4000`); unselected `SLS1`, unselected `C9` and `load_case` `ULS1` filtered out; sorted E2 rows `(C1, ULS1, 0.0)` `P=-1200 -> Pu=1200.0`, `(C1, ULS1, 3000.0)` `P=0 -> Pu=0.0`, `(C1, ULS2, 0.0)` `P=250 -> Pu=-250.0`; 1 `longitudinal_reinforcement_limits` item; `not_checked` host entry. |
| `column-demands-square-uniaxial` | §4.4.2 E3 (B-596 / OQ-Q98), E8 | Square `C1` (`400x400`, `4x4`, `A_bar=314`, `Ag=160000`, `Ast=3768`); `b_mm == h_mm` and `n_bars_b == n_bars_h`; `station 0.0` (`M2=0, M3=-60 -> Mu=60.0, Mu_other=0.0`) and `station 3500.0` M2-only (`M2=-15, M3=0 -> Mu=15.0, Mu_other=0.0`; amendment B-596); `not_checked` host entry. |
| `column-demands-square-unequal-bars` | §4.4.2 E3, E8 | Square `C1` (`500x500`, `n_bars_b=4 != n_bars_h=3`, `A_bar=500`, `Ast=5000`); `axial_flexure_uniaxial` omitted; `not_checked` holds `AXES_UNDECLARED` (`CW-G9`) and the host entry, while `max_axial_strength` and `longitudinal_reinforcement_limits` are emitted. |
| `column-demands-reinforcement-limits-per-column` | §4.4.2 E5, E8 | `C1` (`400x400`, `3x3`, `Ag=160000`, `Ast=4000`, 2 load combos) and `C2` (`400x600`, `3x4`, `Ag=240000`, `Ast=5000`, 2 load combos, `AXES_UNDECLARED` `CW-G9`); `longitudinal_reinforcement_limits` emits 1 item per column (`station_mm: null, case: null`); host entries for both. |
| `column-demands-biaxial` | §4.4.2 E3, E8 | Symmetric `C1` (`500x500`, `3x3`, `A_bar=400`, `Ast=3200`) with `M2=-35, M3=80` -> `Mu=80.0, Mu_other=35.0` emitted (check answers `NEEDS_ENGINEER` AF G-1); host entry. |
| `column-demands-not-checked` | §4.4.2 E2, E6, E7, E8 | Version 2: `C1` (`circular`, C30) -> `FORCES_MISSING`, `SHAPE_NOT_CHECKED` and the host entry; `C2` (`other` W1, S355) and `C3` (rectangular TUBE 300x300, S355, no layout) are `host_only` (`steel`), with no `FORCES_MISSING`, `SHAPE_NOT_CHECKED` or `LAYOUT_MISSING`; `C4` (missing `ULS2`) -> `FORCES_MISSING`, the host entry, and items for `ULS1` and `longitudinal_reinforcement_limits`; `C5` (`400x600`) -> `AXES_UNDECLARED` (`CW-G9`) and the host entry. |
| `column-demands-layout-bar-area` | §4.4.2 E5, E8 | `C1` (`400x400`, `3x3`) with `A_bar = 4.5 cm2` (`450.0 mm2` literal, never `$ref`) and `d_prime = 5.0 cm` (`50.0 mm`), `Ast = 450 * 8 = 3600.0 mm2`; host entry. |
| `column-demands-material-split` (new) | §4.4.2 E7, E8, E3 to E5 | `C1` (S355 steel, rectangular, no layout), `C2` (S355 steel, circular) and `C3` (`other` OTH1, spiral layout answer ignored) are `host_only` with no item and no entry; `C4` (C30, `400x400`, `2x2`, `A_bar=500`, `Ast=2000`, `Ag=160000`, `ULS1` `P=-400, M3=20`) gives `Pu=400.0`, `Mu=20.0`, `Mu_other=0.0`, `lu=3000.0` and the three items, and the host entry. |

## Boundary and contract tests

- `tests/contract/test_column_design_kinds.py`: `test_kind_fixtures` (updated `column_check_items*.json` with literals + `$ref` objects), `test_check_item_inputs_are_ref_objects_or_literals`, and `test_miss_codes_and_host_only_shape` (the `host_design_verdict` code, the `host_only` rows with `MATERIAL_NOT_CONCRETE` and `material_type`, the default `[]`, and refusal of any other code or key).
- `tests/unit/calcs/test_column_demands.py`: `test_refusals`, `test_axes_undeclared`, `test_m2_only_symmetric_puts_sole_moment_in_mu`, `test_items_validate_against_checks`, `test_registration_describe_and_trace` (version 2, `materials` input, E7 and E8 steps), `test_basis_value_bounds_and_types`, `test_layout_basis_values_conversion_and_errors`, `test_layout_input_bounds_overflow_and_duplicate_sections`, `test_missing_refs_sections_spiral_sorting_and_zero_sign`, `test_ratio_limit_above_contract_default_is_refused`, `test_layout_basis_path_does_not_collide_with_trace_step`, `test_layout_basis_paths_with_underscore_and_dot_do_not_collide`, and the new `test_non_concrete_material_is_host_only`, `test_concrete_columns_report_host_design_verdict_gap` and `test_unknown_material_refused` (`INVALID_ARGUMENT`, field `materials`, `received` the name).
- Existing unit expectations changed by E8 (each follows from the rule, listed for the owner): `test_axes_undeclared`, `test_m2_only_symmetric_puts_sole_moment_in_mu`, `test_missing_refs_sections_spiral_sorting_and_zero_sign` (`not_checked` gains the host entries, and `FORCES_MISSING` of C2 is kept beside them), `test_registration_describe_and_trace` (`not_checked` count 1 to 3; `host_design_verdict_entries` 2; `host_only` 0; the `materials` input; the two new outputs).
- `tests/golden/column_design/test_golden.py`: golden suite (body plus hand-derived E3-E5 `expected_trace` for every `column-demands-*` case) and `COLUMN_DESIGN_CALCS` registration check (version 2).
- `tests/contract/test_calc_lock.py` and `tests/rules/test_calc_modules.py`: lock match, draft status, and FB005/import purity rules.

## Reviewer and date

Pending: an independent reviewer subagent (bootstrap mode), then the owner. Version 2 written 2026-11-29 (amendment B-649, OQ-Q108).

## Findings and open points

1. All values derived by `column_demands` or copied from `sections` and `layouts` are stored as literal JSON values in `harness.column_check_items/1`; confirmed basis fields (`fc_MPa`, `fy_MPa`, `k_factor`, `ratio_limit`) are `{"$ref"}` objects into `basis.design_basis/1` (amendment B-578; owner answer 2026-11-19).
2. Local test 3 (spec 0013 §12) is required before leaving `draft` to confirm ETABS `P` sign (`CW-G10`) and local-axis mapping for non-square sections (`CW-G9`).
3. Version 2 (E7, E8) is specified by spec 0013 Q21 on the owner's answer of 2026-11-29. The gap label `CW-G1` is the one of spec 0013 section 11; the calc adds no engineering number.
4. The material values of the golden fixtures (`E_MPa`, `nu_ratio`, `gamma_kN_m3`, `fc_MPa`, `fy_MPa`) are placeholders that the calc does not read; only the material type matters for E7.
