---
id: plan-b083-column-workflow
issue: "B-083"
spec: packages/eng-harness/docs/specs/0013-column-workflow.md
status: draft            # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1, r2, r3]  # r3 from the public_modules entries in pyproject.toml (amendment B-356); r2 from the kinds (amendment B-453)
tasks:
  - id: T1
    title: Column workflow kinds
    # Amendment (B-447, D-12): split from the request models (now T1b). The eight kinds written as ordinary classes
    # measured 322 counted lines, the kinds and requests together 427, over the 400-line cap.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.kinds, eng_harness.kinds.column_design, eng_harness.workflows and more (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/kinds/__init__.py"
      - "packages/eng-harness/src/eng_harness/kinds/column_design.py"
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py"
      - "packages/eng-harness/tests/data/kinds/column_design/*.json"
    max_changed_lines: 340
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py::test_kind_fixtures"
    covers: [AC3]
    depends_on: []
  - id: T1b
    title: Column workflow request models
    # Amendment (B-447, D-12): the request models of spec 4.3, split from T1.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.workflows.column_design
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/_requests.py"
      - "packages/eng-harness/tests/contract/test_column_requests.py"
      - "packages/eng-harness/tests/data/kinds/column_design/requests/**"
    max_changed_lines: 120
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_column_requests.py::test_request_models"
    covers: [AC3]
    depends_on: [T1]
  - id: T2
    title: Calc harness.column_select with golden and property tests
    # Amendment (B-467, documents only): the calc reads the basis field compare.length_mm (spec 0007 4.8 name).
    # Amendment (B-459, D-12): the branch of B-281 measured 313 counted lines against its merge base with build/v1
    # (column_select.py 279, calcs/__init__.py registration 7, column_design/__init__.py 5, calcs.lock.json 5,
    # verification page 14, pyproject.toml 2, CHANGELOG.md 1): one calc module with its registration, so the budget is
    # the measurement plus about 10 percent, and calcs/__init__.py (the registration) joins the files. T2 registers
    # through COLUMN_DESIGN_CALCS and COLUMN_DESIGN_KINDS in calcs/column_design/__init__.py, as calcs/footing/__init__.py
    # does with FOOTING_CALCS and FOOTING_KINDS, so calcs/__init__.py is edited once here and the later calc tasks (T3,
    # T4, T5, T7, T8) add their calcs and kinds in calcs/column_design/__init__.py only.
    # Amendment (B-462, documents only): the calc-module rules test allows kinds.column_design and kinds.edit_cycle
    # (spec 0003 4.3), and T2 registers COLUMN_DESIGN_KINDS in HARNESS_KINDS (_kinds.py), which T1 left out; budget
    # 345 kept (294 counted on the B-281 branch plus about 5 for the registration).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.calcs, eng_harness.calcs.column_design, eng_harness.calcs.column_design.column_select (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.column_select.md"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/column_select.py"
      - "packages/eng-harness/src/eng_harness/calcs/__init__.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/src/eng_harness/_kinds.py"  # COLUMN_DESIGN_KINDS in HARNESS_KINDS (amendment B-462)
      - "packages/eng-harness/tests/rules/test_calc_modules.py"  # allowed imports of spec 0003 4.3 (amendment B-462)
      - "packages/eng-harness/tests/golden/column_design/__init__.py"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py"
      - "packages/eng-harness/tests/data/golden/column_design/column-select-*.json"
      - "packages/eng-harness/tests/property/test_column_select.py"
    max_changed_lines: 345
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-select-names]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-select-story-section]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-select-vertical-boundary]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-select-not-vertical]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-select-unknown-names]"
      - "packages/eng-harness/tests/property/test_column_select.py::test_permutation_invariant"
    covers: [AC4, AC5]
    depends_on: [T1]
  - id: T3
    title: Calc harness.column_demands (sign, axes, length, layout, not-checked reasons)
    # Amendment (B-578, documents only): T3 produces harness.column_check_items/1, so it also updates ColumnCheckItems
    # in kinds/column_design.py (field-aware validation of _Item.inputs; the kind id harness.column_check_items/1
    # stays), its column_check_items*.json fixtures and its contract test,
    # and regenerates calcs.lock.json (already in files; kinds/column_design.py is in the hash closure of
    # harness.column_select as well as harness.column_demands). The separate amendment B-577 handles ColumnReview's
    # member snapshot in T4. column_demands.py types forces with forces.member_end/1 (refusal at input validation,
    # ContractError INVALID_ARGUMENT) and validates basis fields before emitting references; the changed-line estimate
    # rises from 340 to 400 (B-552).
    # Owner answer (2026-11-19): each check whose input model has ratio_limit emits it as
    # {"$ref": "res_<basis id>#/fields/limits.ratio_limit_ratio/value"} (fourth reference-object field beside
    # fc_MPa, fy_MPa and k_factor; all three ACI 318-14 column checks inherit it from CheckInputs).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.calcs, eng_harness.calcs.column_design, eng_harness.calcs.column_design.column_demands (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.column_demands.md"
      - "packages/eng-harness/src/eng_harness/kinds/column_design.py"  # ColumnCheckItems item inputs hold literals or {"$ref"} objects (amendment B-578)
      - "packages/eng-harness/src/eng_harness/calcs/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/column_demands.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py"  # ColumnCheckItems input-shape contract tests (amendment B-578)
      - "packages/eng-harness/tests/data/kinds/column_design/column_check_items*.json"  # valid/invalid fixtures for ColumnCheckItems (amendment B-578)
      - "packages/eng-harness/tests/golden/column_design/test_golden.py"
      - "packages/eng-harness/tests/data/golden/column_design/column-demands-*.json"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py"
    max_changed_lines: 400
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py::test_kind_fixtures"
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py::test_check_item_inputs_are_ref_objects_or_literals"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-demands-compression-tension]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-demands-square-uniaxial]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-demands-square-unequal-bars]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-demands-reinforcement-limits-per-column]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-demands-biaxial]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-demands-not-checked]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-demands-layout-bar-area]"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py::test_refusals"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py::test_axes_undeclared"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py::test_items_validate_against_checks"
    covers: [AC6, AC7]
    depends_on: [T2]
  - id: T3b
    # Amendment (B-596, documents only): code follow-up of L-B282-1 / OQ-Q98. Spec §4.4.2 E3 keeps Mu = |M3|,
    # Mu_other = |M2| for a symmetric section except the M2-only case (Mu = |M2|, Mu_other = 0); biaxial bending stays
    # NEEDS_ENGINEER. Risk is the plan's r1, r2, r3 (same as T3; task schema has no per-task risk field).
    title: Column demands E3 sole nonzero moment in Mu for a symmetric section
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.column_demands.md"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/column_demands.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/tests/data/golden/column_design/column-demands-*.json"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py"
    max_changed_lines: 80
    max_sessions: 1
    tests_first:
      # Amendment (B-596, after the B-452 rule of plan 0011 T12): a golden case node of tests/golden/column_design/test_golden.py cannot be test-first
      # evidence (gate TF008, TF010; see the B-452 comment in plan 0011 T12); the refreshed golden JSON goes in the
      # first test commit and runs in the tests step.
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py::test_m2_only_symmetric_puts_sole_moment_in_mu"
    covers: [AC6]
    depends_on: [T3]
  - id: T4
    title: Calc harness.column_review (members, governing references, changes)
    # Amendment (B-577, documents only): the B-283 writer measured that ColumnReview in kinds/column_design.py has no
    # members field (rejecting members as extra_forbidden) and reuses SummaryChanges whose rows omit source, whereas R4
    # needs every previous member keyed by frame id, source and check id (top is capped by report.top_n, governing holds
    # at most one verdict per frame, and changes holds only deltas). Extend ColumnReview with the complete S5 member
    # snapshot and column-specific change rows carrying the same key, update column_review.json and
    # column_review.invalid.json (preserving the invalid fixture's not_checked status violation) and
    # test_column_design_kinds.py, and regenerate calcs.lock.json (already in files; kinds/column_design.py is in the
    # hash closure of harness.column_select as well as harness.column_review, and harness.column_select.md points to
    # the lock with no literal hash). Raise max_changed_lines from 300 to 360 for the ColumnReview kind models,
    # validators, and lock entry.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.calcs, eng_harness.calcs.column_design, eng_harness.calcs.column_design.column_review (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.column_review.md"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/column_review.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/src/eng_harness/kinds/column_design.py"  # ColumnReview member snapshot and keyed change rows (amendment B-577)
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py"  # kind contract tests for the extended ColumnReview (amendment B-577)
      - "packages/eng-harness/tests/data/kinds/column_design/column_review.json"  # updated valid fixture (amendment B-577)
      - "packages/eng-harness/tests/data/kinds/column_design/column_review.invalid.json"  # updated invalid fixture preserving not_checked status violation (amendment B-577)
      - "packages/eng-harness/tests/golden/column_design/test_golden.py"
      - "packages/eng-harness/tests/data/golden/column_design/column-review-*.json"
      - "packages/eng-harness/tests/property/test_column_review.py"
    max_changed_lines: 360
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-review-sources]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-review-two-ends]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-review-not-checked]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-review-changes]"
      - "packages/eng-harness/tests/property/test_column_review.py::test_ratios_are_referenced_not_computed"
    covers: [AC8]
    depends_on: [T2]
  - id: T5
    title: Calcs harness.column_section_match and harness.column_change_set
    # Amendment (B-580, documents only): the B-284 re-review found that HarnessCalcPort drops the pointer when
    # building RefMeta, and column_section_match appends #/size to the record id whatever field supplied the value,
    # so a size_b / size_h / size_d reference to #/required or #/increment can match on an unrounded dimension while
    # the trace points at #/size (R1 provenance break). T5 therefore also edits the plan 0003 modules
    # packages/eng-harness/src/eng_harness/_calc/_port.py and packages/eng-harness/src/eng_harness/calc.py (RefMeta),
    # plus packages/eng-harness/tests/unit/calcs/test_port.py: the port preserves each input reference with its
    # pointer in RefMeta; column_section_match refuses a size reference whose parsed pointer is not exactly /size
    # (INVALID_ARGUMENT, field size_b, size_h or size_d) and writes the validated reference to the trace; port-level
    # regression cases cover both sibling fields on a harness.section_size/1 record whose required differs from size.
    # Those port regressions fail on T5's current base (pointer dropped today), so they join tests_first. Raise
    # max_changed_lines from 300 to 400 for the shared metadata and port changes. External amendment recorded in
    # plan 0003 §3.
    # Amendment (B-582, documents only): RefMeta.ref in calc.py is in every calc's content-hash closure, so T5's
    # calcs.lock.json rewrite moves every content_sha256; six footing verification records (plan 0010) embed those
    # hashes and must refresh the content-hash line only (nothing else) in the same pull request (footing_resize once
    # that record exists on build/v1). External amendment recorded in plan 0010 §3.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.calcs, eng_harness.calcs.column_design, eng_harness.calcs.column_design.change_set and more (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.column_section_match.md"
      - "packages/eng-harness/docs/verification/calcs/harness.column_change_set.md"
      - "packages/eng-harness/src/eng_harness/calc.py"  # RefMeta keeps the original input reference with its pointer (amendment B-580)
      - "packages/eng-harness/src/eng_harness/_calc/_port.py"  # HarnessCalcPort preserves that reference in RefMeta (amendment B-580)
      - "packages/eng-harness/src/eng_harness/calcs/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/section_match.py"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/change_set.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_layout.md"  # content-hash line only; hash moved by RefMeta.ref in calc.py (amendment B-582)
      - "packages/eng-harness/docs/verification/calcs/harness.footing_plan_size.md"  # content-hash line only; hash moved by RefMeta.ref in calc.py (amendment B-582)
      - "packages/eng-harness/docs/verification/calcs/harness.footing_schedule.md"  # content-hash line only; hash moved by RefMeta.ref in calc.py (amendment B-582)
      - "packages/eng-harness/docs/verification/calcs/harness.footing_status.md"  # content-hash line only; hash moved by RefMeta.ref in calc.py (amendment B-582)
      - "packages/eng-harness/docs/verification/calcs/harness.footing_subjects.md"  # content-hash line only; hash moved by RefMeta.ref in calc.py (amendment B-582)
      - "packages/eng-harness/docs/verification/calcs/harness.footing_resize.md"  # content-hash line only; hash moved by RefMeta.ref in calc.py (amendment B-582); once that record exists on build/v1
      - "packages/eng-harness/tests/golden/column_design/test_golden.py"
      - "packages/eng-harness/tests/data/golden/column_design/column-match-*.json"
      - "packages/eng-harness/tests/unit/calcs/test_port.py"  # RefMeta pointer preservation regressions (amendment B-580)
      - "packages/eng-harness/tests/unit/calcs/test_column_section_match.py"
      - "packages/eng-harness/tests/unit/calcs/test_column_change_set.py"
    max_changed_lines: 400
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-match-one]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-match-none]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-match-ambiguous]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-match-other-material]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-match-boundary]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[column-match-circular]"
      - "packages/eng-harness/tests/unit/calcs/test_column_section_match.py::test_size_must_be_rounding_result"
      - "packages/eng-harness/tests/unit/calcs/test_column_section_match.py::test_size_pointer_must_be_size"
      - "packages/eng-harness/tests/unit/calcs/test_column_change_set.py::test_items_and_refusals"
      - "packages/eng-harness/tests/unit/calcs/test_port.py::test_ref_meta_preserves_pointer"
    covers: [AC9, AC10]
    depends_on: [T2]
  - id: T6
    # Amendment (B-418, documents only): starts only after the documents pull request B-405 (spec 0013 AC13 and §4.5:
    # an id outside the allowlist gives ContractError NOT_FOUND, spec 0010 C4) has merged; see section 3
    # Amendment (B-578, documents only): the code-pack route (_code_packs.py, _port.py, _calc/__init__.py,
    # pyproject.toml, uv.lock) already landed in B-393 (plan 0010 T2) and the three column checks in B-334;
    # B-393 also shipped the column allowlist and batch argument. The lead owns the package ADR required by
    # spec Q12 as a separate documents follow-up (see section 3; lead decision D-19). T6 is a test-only
    # pull request (title type test, test files only, no failing-first run under gate spec 4.7). The changed-line
    # estimate becomes 60 and max_sessions becomes 1. The companion tests in test_code_pack_route.py are expected
    # to pass at T6's base (merged B-393 + B-334 + T3), so tests_first is empty under TF004 and B-482.
    # depends_on becomes [T3] because
    # test_batch_through_calcport stores a harness.column_check_items/1 record conforming to the T3-amended kind.
    title: Code-pack route tests for the three ACI 318-14 column checks
    files:
      - "packages/eng-harness/tests/unit/calcs/test_code_pack_route.py"
    max_changed_lines: 60
    max_sessions: 1
    tests_first: []
    covers: [AC13]
    depends_on: [T3]
  - id: T7
    title: Calc harness.revit_column_update (plan of Revit type changes by reference)
    # Amendment (B-618, documents only): kinds/column_design.py is in the hash closure of column_demands, column_review,
    # reactions_to_joint_loads and safe_equilibrium, so their lock entries move; the two records that quote a content
    # hash follow the lock (as B-513 and B-607).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.calcs, eng_harness.calcs.column_design, eng_harness.calcs.column_design.revit_update (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.revit_column_update.md"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/revit_update.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/src/eng_harness/kinds/column_design.py"  # RevitColumnUpdate expected element and type identities only (amendment B-610)
      - "packages/eng-harness/tests/data/kinds/column_design/revit_column_update*.json"  # valid/invalid fixtures for RevitColumnUpdate expectations (amendment B-610)
      - "packages/eng-harness/tests/golden/column_design/test_golden.py"
      - "packages/eng-harness/tests/data/golden/column_design/revit-update-*.json"
      - "packages/eng-harness/tests/property/test_revit_column_update.py"
      - "packages/eng-harness/docs/verification/calcs/harness.reactions_to_joint_loads.md"  # content-hash literal follows the lock (amendment B-618)
      - "packages/eng-harness/docs/verification/calcs/harness.safe_equilibrium.md"  # as above (amendment B-618)
    max_changed_lines: 380
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-no-change]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-reuse-type]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-new-type-shared]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-name-conflict]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-roles-unmapped]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-shapes]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-orientation-unverified]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-update-origin]"
      - "packages/eng-harness/tests/property/test_revit_column_update.py::test_permutation_invariant"
    covers: [AC11]
    depends_on: [T2]
  - id: T8
    title: Calc harness.revit_column_readback
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.calcs, eng_harness.calcs.column_design, eng_harness.calcs.column_design.revit_readback (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.revit_column_readback.md"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/calcs/column_design/revit_readback.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py"
      - "packages/eng-harness/tests/data/golden/column_design/revit-readback-*.json"
    max_changed_lines: 220
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-readback-pass]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-readback-wrong-type]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-readback-value-mismatch]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-readback-unexpected-change]"
      - "packages/eng-harness/tests/golden/column_design/test_golden.py::test_case[revit-readback-missing-and-not-read]"
    covers: [AC12]
    depends_on: [T7]
  - id: T9
    title: Decision points and rules of the column workflow
    # Amendment (B-573, documents only): rules.lock.json joins the files; required by test_lock, spec 0005 AC14 and plan 0005 T4. Its writer's trial passed the gate with exactly that file set.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.rules, eng_harness.rules.column_design, eng_harness.workflows and more (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/_points.py"
      - "packages/eng-harness/src/eng_harness/rules/column_design.py"
      - "packages/eng-harness/src/eng_harness/decisions.lock.json"
      - "packages/eng-harness/src/eng_harness/rules.lock.json"  # required by test_lock, spec 0005 AC14 and plan 0005 T4 (amendment B-573)
      - "packages/eng-harness/tests/unit/rules/test_column_design_rules.py"
    max_changed_lines: 220
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/rules/test_column_design_rules.py::test_member_action_rules"
      - "packages/eng-harness/tests/unit/rules/test_column_design_rules.py::test_revit_rules"
      - "packages/eng-harness/tests/unit/rules/test_column_design_rules.py::test_lock"
    covers: [AC14]
    depends_on: [T1, T1b]  # T1b: the decision points answer with the request models (amendment B-447)
  - id: T10
    title: Engine and edit-cycle amendments (allowed modes, exported child blocks, generated change sets)
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.block, eng_harness.calcs, eng_harness.calcs.edit_cycle and more (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/block.py"
      - "packages/eng-harness/src/eng_harness/errors.py"
      - "packages/eng-harness/src/eng_harness/engine/_runner.py"
      - "packages/eng-harness/src/eng_harness/workflows/model_edit_cycle/__init__.py"
      - "packages/eng-harness/src/eng_harness/workflows/model_edit_cycle/_cycle.py"
      - "packages/eng-harness/src/eng_harness/calcs/edit_cycle/change_set_check.py"
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/docs/verification/calcs/harness.change_set_check.md"  # amendment B-658: version 2 and its golden diff report (spec 0003 4.2)
      - "packages/eng-harness/src/eng_harness/blocks.lock.json"
      # Amendment (B-652, documents only): errors.py and block.py are in every calc's hash closure, so T10 moves every calc hash;
      # the twelve verification records that quote a content-hash literal follow the regenerated lock (as B-618, B-649).
      - "packages/eng-harness/docs/verification/calcs/harness.footing_layout.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_plan_size.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_resize.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_rows_design.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_rows_dims.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_rows_status.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_rows_subjects.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_schedule.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_status.md"
      - "packages/eng-harness/docs/verification/calcs/harness.footing_subjects.md"
      - "packages/eng-harness/docs/verification/calcs/harness.reactions_to_joint_loads.md"
      - "packages/eng-harness/docs/verification/calcs/harness.safe_equilibrium.md"
      - "packages/eng-harness/tests/unit/test_engine_column_amendments.py"
      - "packages/eng-harness/tests/unit/edit_cycle/test_exports.py"
      - "packages/eng-harness/tests/unit/calcs/test_change_set_check_v2.py"
      - "packages/eng-harness/tests/unit/edit_cycle/test_definition.py"  # amendment B-636: the version pin follows the bump the block lock requires
      - "packages/eng-harness/tests/golden/edit_cycle/test_change_set_check.py"  # amendment B-636: the registration pin follows harness.change_set_check version 2 (AC31)
      - "packages/eng-harness/tests/unit/test_errors.py"  # amendment B-636: the refusal-code list gains MODE_NOT_ALLOWED (AC31, AC23)
    max_changed_lines: 300
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/test_engine_column_amendments.py::test_allowed_modes_refused"
      - "packages/eng-harness/tests/unit/edit_cycle/test_exports.py::test_child_blocks_exported"
      - "packages/eng-harness/tests/unit/calcs/test_change_set_check_v2.py::test_accepts_generated_set"
    covers: [AC31, AC23]   # AC23 in part: the engine refusal; T13 holds the workflow test
    depends_on: [T1]
  - id: T10b
    title: Column calcs v2 - material split in column_demands, host_design_verdict gap and code-pack gap ids in column_review
    # Amendment (B-649, documents only; owner answer OQ-Q108 of 2026-11-29, spec Q21): T11's review cannot give spec Q19
    # and AC18 what they require from the merged calcs (steel rectangular sections are LAYOUT_MISSING; _Miss.code has no
    # host_design_verdict; code-pack gap ids have no path into column_review.gaps). The owner chose to change the calcs.
    # Spec 0003 4.2 and process/10 5: a changed output for an input the calc already took is a new version with a golden
    # diff report, so harness.column_demands and harness.column_review go to version 2 (lock entry: version and hash).
    # kinds/column_design.py is in the hash closure of every calc that imports it or eng_harness._kinds, so those lock
    # entries move too (hash only; as B-577, B-578 and B-618), and the two verification records that quote a content-hash
    # literal follow the lock (harness.reactions_to_joint_loads, harness.safe_equilibrium; B-618). If the regenerated lock
    # moves a hash quoted in another record, the writer reports BLOCKED naming it (no file outside this list is edited).
    # blocks.lock.json, rules.lock.json and decisions.lock.json are not in the list: no block, rule or point module imports
    # a changed module. No engineering number is added; E7 and E8 read model data (spec 4.4.2).
    # Same lock and shared golden module as T3, T4 and T10: merges after T10 or before it, one at a time (section 1).
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/verification/calcs/harness.column_demands.md"  # version 2, golden diff report, E7 and E8 as C items
      - "packages/eng-harness/docs/verification/calcs/harness.column_review.md"  # version 2, golden diff report, R5
      - "packages/eng-harness/docs/verification/calcs/harness.reactions_to_joint_loads.md"  # content-hash literal follows the lock (B-618)
      - "packages/eng-harness/docs/verification/calcs/harness.safe_equilibrium.md"  # as above (B-618)
      - "packages/eng-harness/src/eng_harness/kinds/column_design.py"  # _Miss.code gains host_design_verdict; ColumnCheckItems gains host_only (default []), kind ids stay /1
      - "packages/eng-harness/src/eng_harness/calcs/column_design/column_demands.py"  # version 2: materials input, E7, E8, host_only
      - "packages/eng-harness/src/eng_harness/calcs/column_design/column_review.py"  # version 2: R5 gap ids, host_only
      - "packages/eng-harness/src/eng_harness/calcs/calcs.lock.json"
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py"
      - "packages/eng-harness/tests/data/kinds/column_design/column_check_items*.json"  # valid fixture with host_only and a host_design_verdict entry; invalid fixture with an unknown code
      - "packages/eng-harness/tests/golden/column_design/test_golden.py"  # feeds materials to the column-demands cases
      - "packages/eng-harness/tests/data/golden/column_design/column-demands-*.json"  # every case gains materials; every concrete column gains its host_design_verdict entry; new column-demands-material-split
      - "packages/eng-harness/tests/data/golden/column_design/column-review-*.json"  # new column-review-host-gap, column-review-code-gap-ids, column-review-host-only
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py"
      - "packages/eng-harness/tests/unit/calcs/test_column_review.py"
    max_changed_lines: 260
    max_sessions: 2
    tests_first:
      # Golden case nodes cannot be test-first evidence (gate TF008, TF010; B-452, B-596); the refreshed and new golden JSON
      # goes in the first test commit and runs in the tests step.
      - "packages/eng-harness/tests/contract/test_column_design_kinds.py::test_miss_codes_and_host_only_shape"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py::test_non_concrete_material_is_host_only"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py::test_concrete_columns_report_host_design_verdict_gap"
      - "packages/eng-harness/tests/unit/calcs/test_column_demands.py::test_unknown_material_refused"
      - "packages/eng-harness/tests/unit/calcs/test_column_review.py::test_code_pack_gap_ids_reach_row"
      - "packages/eng-harness/tests/unit/calcs/test_column_review.py::test_host_design_verdict_gap_needs_engineer"
      - "packages/eng-harness/tests/unit/calcs/test_column_review.py::test_host_only_column_status_from_host"
    covers: [AC6, AC7, AC8]   # AC18 is T11's workflow test, which needs this task
    depends_on: [T3, T3b, T4]
  - id: T11
    title: Workflow column_design part 1 - definition, basis fields, scope, review cycle (steps 1 to 10 and 15)
    # Amendment (B-417, documents only): registers column_design by adding its blocks to the shipped-workflow tuple of workflows/__init__.py, which block.discover() reads (plan 0007 T9b, spec 0007 4.2); T12's blocks reach it through the same column_design export.
    # Amendment (B-830, documents only): the ETABS run reaches ETABS through etabs-mcp (spec 0013 Q23), not the Sasaah CSI
    # adapter. The etabs-mcp fake is seeded through its control file (tests/fakes/etabs_mcp/server.py,
    # ETABS_MCP_FAKE_CONTROL, seed), so the column scenario is data written by the workflow conftest below; the CSI fake
    # scenario path leaves the files.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.workflows, eng_harness.workflows.column_design (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/_cycle.py"
      - "packages/eng-harness/src/eng_harness/workflows/__init__.py"  # shipped-workflow registry (amendment B-417)
      - "packages/eng-harness/src/eng_harness/blocks.lock.json"
      - "packages/eng-harness/tests/unit/column_design/__init__.py"
      - "packages/eng-harness/tests/unit/column_design/test_definition.py"
      - "packages/eng-harness/tests/rules/test_column_design_modules.py"
      - "packages/eng-harness/tests/workflow/column_design/__init__.py"
      - "packages/eng-harness/tests/workflow/column_design/conftest.py"  # writes the etabs-mcp fake's column seed (control file seed, amendment B-830)
      - "packages/eng-harness/tests/workflow/column_design/test_cycle.py"
      - "packages/eng-harness/tests/workflow/column_design/test_checks.py"
    max_changed_lines: 400
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/column_design/test_definition.py::test_workflow_definitions"
      - "packages/eng-harness/tests/rules/test_column_design_modules.py::test_modules_follow_block_rules"
      - "packages/eng-harness/tests/workflow/column_design/test_cycle.py::test_review_only_cycle"
      - "packages/eng-harness/tests/workflow/column_design/test_checks.py::test_gaps_reach_review"
    covers: [AC1, AC2, AC15, AC18]   # AC1 for column_design; T13 adds column_revit_update
    # Amendment (B-649, documents only): T10b makes the calcs report what AC18 needs. T11's _cycle.py passes the read set's
    # materials beside sections to harness.column_demands (spec 4.6 steps 7, 8); the source of model.sections/1 and
    # model.materials/1 in the ETABS run is open (spec Q22).
    # Amendment (B-649 with B-648; OQ-Q107, OQ-Q108): the ETABS run of T11 also waits for plan 0002 T25 (sections and materials, spec 0013 Q22).
    # Amendment (B-698, documents only; plan 0016 T8, ADR-0037): that ETABS run now waits for plan 0016 T4 (etabs-mcp reader: sections and typed materials) instead of plan 0002 T25 (superseded).
    # Amendment (B-727, documents only): block code reads through ctx.tool (spec 0001 4.1.2), so the ETABS run waits
    # for plan 0016 T10 (etabs_read_model_state serving model.sections/1 and model.materials/1) rather than T4 alone
    # (T10 depends on T4).
    # Amendment (B-830, documents only): external plan 0016 T10, T11, T12 and T13 are merged; the ETABS run also waits
    # for plan 0016 T14 (etabs_get_design_results stored as harness.csi_design_results/1, spec 0016 AC28), because step 7
    # harness.host_design_verdicts reads those rows (spec 0013 4.6, Q23).
    depends_on: [T3, T4, T6, T9, T10, T10b]
  - id: T12
    title: Workflow column_design part 2 - proposals, rounding and match, decisions, apply, design record (steps 11 to 14)
    # Amendment (B-830, documents only): as in T11, the etabs-mcp fake's column scenario is data written by the workflow
    # conftest (seed through the fake's control file, tests/fakes/etabs_mcp/server.py, ETABS_MCP_FAKE_CONTROL); the CSI
    # fake scenario path leaves the files.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.workflows, eng_harness.workflows.column_design (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/_cycle.py"
      - "packages/eng-harness/src/eng_harness/blocks.lock.json"
      - "packages/eng-harness/tests/workflow/column_design/conftest.py"  # writes the etabs-mcp fake's column seed (control file seed, amendment B-830)
      - "packages/eng-harness/tests/workflow/column_design/test_cycle.py"
      - "packages/eng-harness/tests/workflow/column_design/test_proposals.py"
    max_changed_lines: 380
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/column_design/test_cycle.py::test_revise_applies_section"
      - "packages/eng-harness/tests/workflow/column_design/test_cycle.py::test_missing_section_then_hand_edit"
      - "packages/eng-harness/tests/workflow/column_design/test_cycle.py::test_hand_edit_kept_and_flagged"
      - "packages/eng-harness/tests/workflow/column_design/test_cycle.py::test_design_record"
      - "packages/eng-harness/tests/workflow/column_design/test_proposals.py::test_one_batched_screen"
    covers: [AC16, AC17, AC19, AC20, AC22]
    # Amendment (B-830, documents only): external plan 0016 T10, T11, T12 and T13 are merged; the next cycle's
    # analysis, design and host verdicts also wait for plan 0016 T14 (spec 0016 AC28), as in T11.
    depends_on: [T5, T11]
  - id: T13
    title: Workflow column_revit_update (steps R1 to R9)
    # Amendment (B-417, documents only): adds column_revit_update to the shipped-workflow tuple of workflows/__init__.py, which block.discover() reads (plan 0007 T9b, spec 0007 4.2).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.workflows, eng_harness.workflows.column_design (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/__init__.py"
      - "packages/eng-harness/src/eng_harness/workflows/column_design/_revit.py"
      - "packages/eng-harness/src/eng_harness/workflows/__init__.py"  # shipped-workflow registry (amendment B-417)
      - "packages/eng-harness/src/eng_harness/blocks.lock.json"
      - "packages/eng-harness/tests/unit/column_design/test_definition.py"
      - "packages/eng-harness/tests/workflow/column_design/conftest.py"
      - "packages/eng-harness/tests/workflow/column_design/test_revit_update.py"
      - "packages/eng-harness/tests/fakes/sasaah_revit/scenarios/columns/**"
    max_changed_lines: 400
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/column_design/test_revit_update.py::test_mode_refused"
      - "packages/eng-harness/tests/workflow/column_design/test_revit_update.py::test_etabs_changed_after_design"
      - "packages/eng-harness/tests/workflow/column_design/test_revit_update.py::test_update_by_reference"
      - "packages/eng-harness/tests/workflow/column_design/test_revit_update.py::test_lengths_by_reference"
      - "packages/eng-harness/tests/workflow/column_design/test_revit_update.py::test_unmatched_never_written"
      - "packages/eng-harness/tests/workflow/column_design/test_revit_update.py::test_declined_and_readback_failure"
    covers: [AC1, AC23, AC24, AC25, AC26, AC27, AC28]   # AC1 for column_revit_update
    # Amendment (B-830, documents only): its R2 reads ETABS through etabs-mcp (etabs_read_model_state, plan 0016 T10,
    # merged; spec 0013 4.6 R1, R2, Q23). The Revit side (R3 to R9) is unchanged.
    depends_on: [T7, T8, T12]
  - id: T14
    title: Report renderers, verdict-source audit and the local-testing list
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.report (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/report/_column_design.py"
      - "packages/eng-harness/src/eng_harness/report/_sections.py"
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/tests/unit/report/test_column_design_report.py"
      - "packages/eng-harness/tests/workflow/column_design/test_audits.py"
    max_changed_lines: 260
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/report/test_column_design_report.py::test_sections"
      - "packages/eng-harness/tests/workflow/column_design/test_audits.py::test_value_and_verdict_sources"
    covers: [AC21, AC30]
    depends_on: [T13]
  - id: T15
    title: Replay crash matrix of both workflows
    files:
      - "packages/eng-harness/tests/replay/column_design/**"
    max_changed_lines: 60
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/replay/column_design/test_resume.py::test_crash_matrix_design"
      - "packages/eng-harness/tests/replay/column_design/test_resume.py::test_crash_matrix_revit"
    covers: [AC29]
    depends_on: [T13]
---

# Implementation plan: the column workflow (`column_design`, `column_revit_update`)

## 1. Approach

The workflow is composed from parts that other plans build: the edit cycle's child blocks and calcs
([plan 0007](0007-model-edit-cycle.md)), the calcs framework and `harness.section_round`
([plan 0003](0003-calcs.md)), the decision layer ([plan 0005](0005-decisions.md)), the Revit adapter and
`harness.frame_element_map` ([plan 0011](0011-revit-adapter.md)), and the ACI 318-14 column checks
([structural-codes plan 0004](../../../structural-codes/docs/plans/0004-aci318-14-column-checks.md)). This plan adds the
column-specific kinds, six calcs, decision points, two blocks, report parts and tests. B-393 shipped the shared
code-pack route, including the column allowlist and the `batch` argument (amendment B-578).

Risky parts first. The R1 calcs come before any workflow code, each with hand-derived golden cases: the selection
(T2), the demands with their sign and axis rules (T3, the riskiest: a wrong sign or axis is a wrong verdict), the
review (T4), the proposal path (T5), and the Revit plan and read-back (T7, T8). T6 adds companion tests for the merged
code-pack route (amendment B-578). The engine and edit-cycle amendments (T10) land before the blocks and run the
existing engine and edit-cycle suites for regression coverage. T10b (amendment B-649, OQ-Q108) moves `harness.column_demands`
and `harness.column_review` to version 2, so that the review carries the material split, the CW-G1 entry and the code-pack
gap ids that T11's test needs. Then the blocks: the review cycle
(T11), the proposal and apply path (T12), and the Revit run (T13). The report and audits (T14) and the crash matrix
(T15) close the plan.

For test-first tasks ([process/05](../../../../design/process/05-testing-and-verification.md) §9), the first commit
holds the `tests_first` tests (and, for calc tasks, golden files with hand-derived expected values and a `derivation`
field). Those tests fail on the task's base before implementation. T6 is a test-only PR and is exempt from the
failing-first rule under gate §4.7. Its companion tests pass on its base, so `tests_first: []` follows the B-482
precedent and TF004 (amendment B-578). `max_changed_lines` estimates counted non-test lines (B-552).
Several tasks edit `CHANGELOG.md`, `calcs.lock.json`, `blocks.lock.json` or the shared golden test module,
so they merge one after another; the registry serializes T3, T4 and T5 (each depends only on T2, so
`depends_on` alone does not order them). Nothing in this plan needs a host program in CI.

R1 content in bootstrap mode ([ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4): calcs and
rules are registered `draft` and no approval is added; `src/eng_harness/calcs/`, `src/eng_harness/rules/` and
`tests/data/golden/` are protected paths, so each calc and rule pull request is R1 and lists the calc ids and content
hashes for the owner queue. The code checks stay `draft` in their pack (CK-AC5); every workflow test runs in the
`trial` run class. No golden value comes from a code text: the column-demand cases test conversions (sign, axis
selection, bar count, length), not code capacities.

## 2. Tasks

**T1 Kinds** (spec §4.2). The eight `harness.*` kinds with strict models, written as ordinary classes, and registration
beside the edit-cycle kinds.

**T1b Requests** (spec §4.3). `ColumnScopeRequest`, `ColumnLayoutRequest` and `ColumnProposalRequest`, with the refused
variants (`spiral`, `special_seismic: true`) parsed so the engineer sees a reasoned refusal with the gap id. Amendment
B-447 (D-12): split from T1, whose explicit kinds alone measured 322 counted lines.

**T2 `harness.column_select`** (spec §4.4.1). Name and story-section resolution, the exact verticality test against
`compare.length_mm`, shape and material per column, issues, and the shared golden test module for the column calcs. T2
also registers `COLUMN_DESIGN_KINDS` in `HARNESS_KINDS` (`_kinds.py`), so the CalcPort can store column calc results.
Amendment (B-462).

**T3 `harness.column_demands`** (spec §4.4.2; amendment B-578). Updates `ColumnCheckItems` in `kinds/column_design.py`
with field-aware validation of `_Item.inputs`. For each supplied field, require a strict JSON integer for
`n_bars_b` and `n_bars_h`, exactly `"tied"` for `transverse_kind`, and a `{"$ref": "..."}` object validated by
`eng_contract.refs.Ref` for `fc_MPa`, `fy_MPa`, `k_factor` and `ratio_limit` (owner answer 2026-11-19). Require a
strict JSON integer or finite float for each remaining numeric input. Exclude booleans and coercion. The
check-model test below verifies that every required field of the check's input model is present, every emitted
name is a field of that model, and the emitted names equal the §4.4.2 list for that check (`ratio_limit`
included). Keep the `harness.column_check_items/1` id. Amendment B-577 covers `ColumnReview`'s member snapshot.

Update `tests/data/kinds/column_design/column_check_items*.json` and `tests/contract/test_column_design_kinds.py`.
The valid fixture round-trips literal values and basis reference objects with the `$ref` alias.
`test_check_item_inputs_are_ref_objects_or_literals` exercises each invalid shape in a separate case by replacing
one otherwise valid input: a bare `RefString`, a float in each bar-count field, `"spiral"`, a numeric literal in
each basis-reference field, a malformed reference object, a reference object in a numeric-literal field, a
numeric string, a boolean, and a non-finite float.

T3 types the `forces` input with `forces.member_end/1` (`ref_kinds={"forces.member_end/1"}`), so non-`host_local/1` `sign_convention` fails at input
validation (`ContractError` `INVALID_ARGUMENT`, nothing stored); checks presence and confirmation of the §4.7 A basis
fields before emitting any reference (`ContractError` `INVALID_ARGUMENT`, `field = basis.fields.<path>`, nothing
stored). Rows per selected column and combination; `Pu_kN = −P_kN`; the axis rule for sections symmetric by geometry
and layout only (`b_mm == h_mm` and `n_bars_b == n_bars_h`) and `AXES_UNDECLARED` otherwise; `Ag_mm2 = b_mm·h_mm` and
one reinforcement-limits item per column with `case: null`; `lu_mm` from the frame length; `Ast_mm2` from the layout;
emits literal JSON values (equal to E3–E5 trace steps), `"tied"`, and `{"$ref": "res_<basis id>#/fields/<path>/value"}`
for `fc_MPa`, `fy_MPa`, `k_factor` and `ratio_limit` per spec §4.4.2 (`ratio_limit` → `limits.ratio_limit_ratio`; owner answer 2026-11-19); `not_checked` reasons; the trace steps E3 to E5. `test_column_demands.py::test_items_validate_against_checks` validates every emitted item against its real `aci318_14` check input model under `InputPolicy(require_refs=True)` and checks that every required field of the check's input model is present, every emitted name is a field of that model, and the emitted names equal the §4.4.2 list for that check (`ratio_limit` included); the golden harness uses a fixed result-id source so basis references are deterministic. The verification record names each conversion as a C item for the owner (contract G-3, CW-G9 to CW-G11).

**T3b `harness.column_demands` E3 M2-only exception** (spec §4.4.2 E3; amendment B-596; OQ-Q98; L-B282-1). After T3,
update `column_demands.py` so that for a section symmetric by geometry and layout only the M2-only case changes: when
`|M3|` is 0 and `|M2|` is non-zero, `Mu = |M2|` and `Mu_other` is 0 (keeping the fixed assignment except for the
M2-only case); the biaxial, M3-only and both-zero mappings and the biaxial golden are unchanged. Refresh the
square-uniaxial golden (`column-demands-square-uniaxial`) and its E3–E5 expected trace, the unit test
`test_m2_only_symmetric_puts_sole_moment_in_mu` (fails first on the merged T3 mapping), verification record
`docs/verification/calcs/harness.column_demands.md` C item 2 (the new M2-only exception, biaxial unchanged), the
`column-demands-square-uniaxial` table row, and its Method source line (add B-596 / OQ-Q98); the golden's expected
trace steps E3 (their formulas for the M2-only row) and the `calcs.lock.json` entry for `harness.column_demands`.
Risk remains the plan's r1, r2, r3.

**T4 `harness.column_review`** (spec §4.4.3). Reads the host and code verdict sets by reference (separate named
top-level reference fields for the three code checks), filters to the selected columns, members per 0003 S5, governing
references, `not_checked` as `NEEDS_ENGINEER`, changes from the previous review. The property test proves that every
ratio in the output equals the ratio of the verdict it references. Amendment (B-577, documents only): `ColumnReview` in
`kinds/column_design.py` gains the complete `members` snapshot and column-specific `changes` rows keyed by frame id,
`source` and check id; `column_review.json`, `column_review.invalid.json` (preserving its `not_checked` violation) and
`test_column_design_kinds.py` are updated alongside it, and `calcs.lock.json` is regenerated (which also updates the
entry of `harness.column_select`, whose hash closure includes `kinds/column_design.py`).

**T5 Proposal calcs** (spec §4.4.4). `harness.column_section_match` (top-level `size_b` and `size_h`, or
`size_d`, each a `harness.section_size/1` reference whose pointer is exactly `/size`; exact tolerance comparison;
`matched`, `no_section_in_model`, `ambiguous`) and `harness.column_change_set` (names only; refusals with CW-G3).
Amendment (B-580, documents only): the port preserves each input reference with its pointer in `RefMeta`
(`calc.py`, `_calc/_port.py`); the matcher refuses a size reference whose parsed pointer is not `/size`
(`INVALID_ARGUMENT`, field `size_b`, `size_h` or `size_d`) and writes the validated reference to the trace; port-level
regression `test_port.py::test_ref_meta_preserves_pointer` covers `#/required` and `#/increment` on a record whose
`required` differs from `size`, and `test_column_section_match.py::test_size_pointer_must_be_size` covers the calc
refusal (both fail on T5's current base, so both are in `tests_first`).
Amendment (B-582, documents only): T5 may refresh only the content-hash line in the six footing verification records (`harness.footing_layout`, `harness.footing_plan_size`, `harness.footing_schedule`, `harness.footing_status`, `harness.footing_subjects`, and `harness.footing_resize` once that record exists on build/v1) so each matches the lock after `RefMeta.ref` moves every calc's `content_sha256`; nothing else in those records.

**T6 Code-pack route tests** (spec §4.5, AC13; amendment B-578). The route itself (`_calc/_code_packs.py`, `_port.py`,
`COLUMN_CHECK_IDS`, `batch` argument, `pyproject.toml`, `uv.lock`) already merged in B-393 (plan 0010 T2), and the
three column checks merged in B-334 (structural-codes plan 0004 T5). T6 is therefore a test-only task (`test(eng-harness): ...`,
`tests_first: []` per TF004 and the B-482 precedent) depending on T3 for the amended `harness.column_check_items/1`
kind, adding companion coverage in `tests/unit/calcs/test_code_pack_route.py`:
`test_batch_through_calcport` (real `aci318_14` registry through `HarnessCalcPort.run` in `trial` mode on a conforming
`harness.column_check_items/1` and `basis.design_basis/1`, asserting one trace per item in order, `draft: true`, exact
`parents` `[items, basis]` for every check, `RefInput`/`LiteralInput` split including `ratio_limit` as a `RefInput`,
and stored-value equality). For `test_ref_strings_refused` and
`test_literal_fc_refused`, use a permissive stored-list fixture that accepts raw item inputs. Resolve the list
through `batch` and assert that the route returns `INVALID_ARGUMENT` with no verdict stored, for a bare
`RefString` (`field = items[0].<name>`) and for a literal `fc_MPa` under `require_refs`, respectively.
Run `test_production_refused` and `test_only_listed_checks` with the column ids. T6 starts after B-405 (already merged)
and structural-codes core plan T15 (`CheckMeta.version`, B-442, already merged).

**T7 `harness.revit_column_update`** (spec §4.4.5). Targets by shape as references to ETABS `model.sections/1` fields,
`no_change`, reuse of an equal type, one new type per family and ETABS section, name clashes, and the `origin` of
each assignment from the design record's changed frames. Amendment B-610 adds explicit validated `role_statuses`
and `revit_placements` inputs, the U5 rotation reference order, the U10 Revit placements permutation, and the U7
read-back identity fields in `harness.revit_column_update/1`.
The T7 golden cases follow U2, U4 and U5 as clarified (amendment B-614, owner answers of 2026-11-26).

**T8 `harness.revit_column_readback`** (spec §4.4.6). Type and value checks per planned element and type, unplanned
type changes, missing elements, `NOT_READ`, `stale_ok` on `before` only. B1 and B2 use the identity fields supplied by
T7 (amendment B-610). The top-level `sections` reference input points to the same ETABS `model.sections/1` record
that T7 used for the plan's role references. Goldens follow amendment B-621.

**T9 Points and rules** (spec §4.8). The four points with their state models, the rules `cm.no_proposal` (only
for `PASS` columns), `cm.fail_matched`, `map.clean`, `rr.pass`, policy without the model and language-model tiers, lock entries.
Amendment (B-573, documents only): `rules.lock.json` joins T9's files; required by `test_lock`, spec 0005 AC14 and
plan 0005 T4 lock. Its writer's trial passed the gate with exactly that file set.

**T10 Amendments** (spec §11 Q2 to Q4). `WorkflowDef.allowed_modes` with `RunRefused MODE_NOT_ALLOWED` before
`run_started`; the edit cycle exports `read_state`, `apply_change_set`, `run_and_summarize` and `finish`, and
`apply_change_set` takes a change-set reference; `harness.change_set_check` version 2 accepts a
`harness.generated_change_set/1` reference beside the answer field. The edit-cycle suite of plan 0007 passes
unchanged (only its imports may change), except the version pin of `test_definition.py` (amendment B-636): a block's
code hash is its module source, so editing `_cycle.py` and `__init__.py` changes the hash of `model_edit_cycle` and of
the child blocks in those modules, and the block lock (`VERSION_BUMP_REQUIRED`) requires their versions to go up by one.
T10 bumps exactly the versions the lock names and regenerates `blocks.lock.json`.
`run_and_summarize` also takes `engineer_turn: bool` (default true); the column workflow passes false (amendment B-638,
spec Q18). T11 binds the model as a `ModelFile` and returns the review with `record: null`; CW-G1 reaches the review as a
`not_checked` item on every concrete column (spec Q19, Q20; produced by `harness.column_demands` version 2, T10b, spec Q21).
The two other pins that AC31 changes by definition follow as well: the registration test of `harness.change_set_check`
(version 2) and the refusal-code list of `tests/unit/test_errors.py` (`MODE_NOT_ALLOWED`).

**T10b Column calcs version 2** (spec §4.4.2 E7, E8; §4.4.3 R5; Q21; amendment B-649, owner answer OQ-Q108). 1.
`harness.column_demands` takes `materials` (`model.materials/1`, by reference) and splits by material type: a column whose
material is not `concrete` is `host_only` (`MATERIAL_NOT_CONCRETE`) with no item and no `not_checked` entry, so a steel
rectangular section is never `LAYOUT_MISSING`; an unknown material name is `INVALID_ARGUMENT` (`materials`); every
concrete column gets the `not_checked` entry `host_design_verdict` with gap `CW-G1`. 2. `kinds/column_design.py`: `_Miss.code`
gains `host_design_verdict`; `ColumnCheckItems` gains `host_only` (default `[]`); the kind ids stay `/1`. 3.
`harness.column_review` reads `host_only` (no effect on `not_checked` or `gaps`) and puts the code-pack gap ids of
`NEEDS_ENGINEER` verdicts, read from the trace messages of the `verdicts.set/1`, into the row's `gaps` (R5). 4. Both calcs are
version 2; the lock gets their new version and hash and the hash only for every other calc whose closure holds
`kinds/column_design.py`; the verification records of both calcs carry the golden diff report (each refreshed
`column-demands-*` case: the added `host_design_verdict` entry and the `materials` input) and name E7, E8 and R5 as C items for
the owner. Fixtures and goldens are hand-derived and synthetic. The column checks, the basis fields and every conversion of
version 1 are unchanged.

**T11 Review cycle** (WS steps 1 to 10 and 15). The definitions and basis fields of `column_design`, the scope and
layout requests, the cycle with selection, analysis and design through the edit cycle's `run_and_summarize`, the frame
forces read, host verdicts, demands, the code checks through T6, the review, the engineer turn, and the finish. The
etabs-mcp fake is seeded through its control file (`tests/fakes/etabs_mcp/server.py`, `ETABS_MCP_FAKE_CONTROL`,
`seed`) with the column scenario as data written by the workflow conftest
(`tests/workflow/column_design/conftest.py`): frames, sections, combinations, frame forces and steel design ratios
(amendment B-830). Amendment
(B-417): the task registers `column_design` by adding its blocks to the shipped-workflow tuple of
`workflows/__init__.py`, which `block.discover()` reads (plan 0007 T9b); `blocks.lock.json` is regenerated from it.

**T12 Proposal and apply** (WS steps 11 to 14). The proposal request, rounding per dimension, matching, `decide_many`,
the generated change set, `apply_change_set`, and the design record after promotion.

**T13 Revit run** (WS steps R1 to R9). Mode refusal, the ETABS fingerprint gate, the Revit working copy and reads,
the map and its decision, the update plan, the approval, the ordered writes with references, the read-back and its
decision, sign-off; the Revit fake gains a column scenario with families, types and role parameters. Amendment (B-417):
the task adds `column_revit_update` to the same tuple of `workflows/__init__.py` (plan 0007 T9b).

**T14 Report and audits** (spec §4.10). Renderers for both runs (verdict sources, size chain, map, plan, read-back,
unsaved-document notice, draft marks), `audit_verdict_sources`, and the column section of `docs/local-testing.md`
(spec §12, items 1 to 8).

**T15 Crash matrix.** Test code only: the engine killed at every step of both workflows against the fake processes.

## 3. Dependencies

- Runtime: no new third-party package. `eng-harness` already depends on the workspace packages `structural-codes` and
  `aci318-14` from B-393 (plan 0010 T2, CF §1; amendment B-578). Development: none new.
- Before T1: plan 0003 T4 (kind registration) and plan 0007 T1a (edit-cycle kinds; T1 was split, amendment B-386).
- Before T2 to T5, T7, T8: plan 0003 T1 to T6 (calc framework, golden infrastructure); T5 also needs plan 0003 T11
  (`harness.section_round`); T7 and T8 need plan 0011 T6 (Revit kinds and role map) and T12 (`harness.frame_element_map`).
- Before T6: plan 0003 T5 (`HarnessCalcPort`), plan 0010 T2 (B-393 shared code-pack route), structural-codes core plan
  0001 T8 (`evaluate_batch`) and T11 (lifecycle and mode usability), structural-codes plan 0004 T5 (B-334 column checks),
  B-405 (`NOT_FOUND`, spec 0010 C4), and T3 (amendment B-578: amended `harness.column_check_items/1` kind).
- Before T9: plan 0005 T4 and T9 (rules, `decide_many`).
- Before T10: engine plan 0001 (`block.py`, `_runner.py`) and plan 0007 T8, T9b and T2 (the blocks and the check it
  amends).
- Before T10b: T3, T3b and T4 (the calcs it versions).
- Before T11: T10b (the review carries the material split, CW-G1 and the gap ids; spec Q21); plan 0007 T9b (the cycle blocks) and T4b (`harness.host_design_verdicts`; amendment B-511); plan 0016 T10, T11, T12 and T13 (merged:
  the etabs-mcp composed reads, the cycle's ETABS path and the port wiring) and T14 (design results stored as
  `harness.csi_design_results/1` for the host verdicts; amendment B-830), in place of plan 0002 T4 (the CSI fake);
  plan 0004 T5 (`FieldSpec`).
- Before T13: plan 0011 T7 to T11 and T15 (reader, edits, attended writes, reconciliation, session, wiring) and T2 (the
  Revit fake).
- Before T14: plan 0007 T10 (`audit_value_sources` and the report sections).
- B-484 settled spec C1. T3 uses the merged §4.7 Table A paths `materials.concrete_fc_MPa`,
  `materials.rebar_fy_MPa`, `columns.effective_length_factor_ratio` and `limits.ratio_limit_ratio`
  (amendment B-578; owner answer 2026-11-19 for `ratio_limit`).
- Owner decisions that do not block T1 to T15: the spec's Q1 to Q11 (the recommendations are implemented).
- Documents follow-up for spec Q12 (amendment B-578). The lead owns a separate documents task to write the
  short workspace code-packs ADR under `docs/adr/` (recommendation adopted by lead decision D-19). The ADR
  records the workspace dependencies on `structural-codes` and `aci318-14` under rule A10 and their impact after
  the repository split (ADR-0028).

## 4. Verification

- Local gate per task (`uv run eng-gate check` once available; until then ruff, mypy strict and pytest with coverage
  from `packages/eng-harness/`); the pull request links its CI run.
- Fake-host workflow tests run the CSI and Revit fakes as real processes through the harness launcher (POSIX in Linux
  CI), with the real `aci318-14` pack.
- Review: correctness, Python, type-design, silent-failure and test lenses on every task; the R1 source-check lens on
  T2 to T5, T7 to T9 (no literal, every value from the basis, an answer or a read; golden values derived by hand); the
  security lens on T6 and T10 (the allowlist of check ids and the mode refusal). Second-family review and owner
  approvals are `awaiting owner` (ADR-0028 §4).
- Needs local test (spec §12, listed in `docs/local-testing.md` by T14): every step that drives ETABS or Revit, the
  sign and axis conventions, the owner's column families, and the benchmark. No task claims a live result.
- Owner queue after the plan: the spec's Q1 to Q11, C1 to C4, CW-G1 to CW-G12, and the calc ids, rule ids and content
  hashes of T2 to T5, T7 to T9, and of `harness.column_demands` and `harness.column_review` version 2 (T10b).

## 5. Rollback

Each task is one squash-merged pull request into `build/v1`; reverting it removes it and its dependants. T10 changes
shared code: its revert restores the edit cycle's own change-set path and removes `allowed_modes`, and the engine and
edit-cycle suites are its regression tests. Calcs and rules are registered `draft`; a defective one is withdrawn
through `approvals.yaml` in a later change, never edited under its id. T10b's revert returns both calcs to version 1 and the lock to its previous entries; it needs T11 reverted first. Nothing here writes to ETABS or Revit in CI.
