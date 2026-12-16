# harness.column_design_record

- Calc id, version and content hash: `harness.column_design_record` v1; the hash is the entry in `src/eng_harness/calcs/calcs.lock.json`
- Status: draft (bootstrap mode, ADR-0028 section 4; owner approval awaited, spec 0013 CW-G12)
- Method source: spec 0013 section 4.2 and 4.6 step 15 (plan 0013 T12). Input: the accepted revision identity (snapshot name), the model fingerprint, the file hash, the frames changed across the run (frame id, from section, to section) and the selection and review references, all hand-over literals from the workflow. Output `harness.column_design_record/1` with the changed frames sorted by frame id. No basis field is read and no engineering constant is held. The kind was a plain payload in T1; T12 makes it a calc payload because the calc port is the only store a block can reach.
- Tests: `tests/workflow/column_design/test_cycle.py::test_design_record` (AC22: one accepted, promoted run stores the snapshot revision name, the model fingerprint and file hash, the changed frame with its from and to sections, and the selection and review references)
- Reviewer and date: awaiting review
- Findings and open gaps: a duplicate `frame_id` in `changed` is `INVALID_ARGUMENT`. The fingerprint and file hash are those of the acceptance snapshot save taken before promotion (the only block-visible file identity); the promoted file is a copy of that working file.
