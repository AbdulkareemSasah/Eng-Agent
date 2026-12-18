"""The isolated-footing walk over the synthetic server processes (lane 18 P3; test code, never packaged).

`write(workspace_dir, project_dir)` prepares a workspace a run of `isolated_footing_design` can start from:

- `<workspace_dir>/harness.toml` with `[servers.etabs_mcp]` and `[servers.safe_mcp]` sections launching the
  synthetic fakes (`etabs_mcp/server.py`, `safe_mcp/server.py`) with the current interpreter, the minimum
  `[calc]` table the run layer requires, and the two host-program tables the sections name;
- the fakes' control files (`etabs-control.json`, `safe-control.json` in the workspace), seeded with one
  synthetic column model (ETABS) and one synthetic footing model (SAFE);
- the model files in `project_dir` (`tower.EDB`, `footing.FDB`).

Every seeded value is a synthetic test input, labelled so here and in the files: one column `C1` on joint `J1`
(0, 0), pattern reactions DEAD (FX 10 kN, FZ 500 kN, MY 40 kNm) and LIVE (FZ 300 kN) on `J1`, combination
reactions S1 (FZ 576 kN, MY 50 kNm) and U1 (FZ 800 kN), a SAFE point `P1` at (0, 0) receiving the negatives of
the pattern reactions, seeded SAFE base reactions within the stand equilibrium tolerance (DEAD 503 kN against
500 kN applied, LIVE 301.8 kN against 300 kN), and one seeded soil-pressure row under S1 (ks 20000 kN/m3,
u3 -12.5 mm, the fake's own formula giving 250 kPa). No case reproduces a project and no value is an
engineering result.

The build pins are the allowlist pins of the two adapters (`adapters/etabs_mcp/_allowlist.toml`,
`adapters/safe_mcp/_allowlist.toml`: commits and the fakes' reported version `0.1.0`). A section profiled
through `python*` without `--project` names no server checkout by its command, so the build check keeps the
shared checks only and never compares `uv_lock_sha256` (`servers/_buildcheck.py`, `standalone_checkout`): the
etabs lock value below is the shape pin the etabs session tests use, and the safe lock value is the one its
build-ports preflight test names for the pinned commit.

Run as a script: `python footing_walk.py <workspace_dir> <project_dir>` (with the project environment active,
for example `uv run python ...` from the workspace root) writes the same files and prints their paths.
"""

import json
import sys
from pathlib import Path

ETABS_COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # etabs-mcp allowlist pin (spec 0016)
SAFE_COMMIT = "4e07f758b4088f1cf325133f33654b290b1d5437"  # safe-mcp allowlist pin (spec 0017)
ETABS_UV_LOCK_SHA256 = "1" * 64  # shape pin of the etabs session tests; never compared for an interpreter section
SAFE_UV_LOCK_SHA256 = (
    "c91dd105848db7fafcd1e9934a22f869d56ee23e8b32e437998534573455a59d"  # the safe preflight test's pin
)
SERVER_VERSION = "0.1.0"  # the version both fakes report for their pinned commits

ETABS_FAKE = Path(__file__).resolve().parent / "etabs_mcp" / "server.py"
SAFE_FAKE = Path(__file__).resolve().parent / "safe_mcp" / "server.py"
ETABS_CONTROL_NAME = "etabs-control.json"
SAFE_CONTROL_NAME = "safe-control.json"
TOWER_NAME = "tower.EDB"
SAFE_MODEL_NAME = "footing.FDB"
ETABS_PID = 4242  # the pid the etabs fake binds its instance to (its server.py `PID`)


def _etabs_seed(model_path: Path) -> dict[str, object]:
    """One synthetic analysed ETABS model: column C1 on J1, patterns DEAD/LIVE, combinations S1/U1.

    Boundary-unit seed shapes follow the fake's own seed conversion (its `_seed_kinds` tests): stories,
    grids and joints in millimetres, section dims under `dims_mm`, materials under their suffixed fields.
    The model stands open in the attached instance at `model_path` (the harness binds an attached model by
    its status path), already analysed, so the workflow's reads run on the original under work-on-copy.
    """
    joints = [
        {"name": "J1", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0, "label": "P1", "story": "S1", "restraint": [True] * 6},
        {
            "name": "J3",
            "x_mm": 0.0,
            "y_mm": 0.0,
            "z_mm": 3500.0,
            "label": "P1",
            "story": "S1",
            "restraint": [False] * 6,
        },
    ]
    reactions = [
        {
            "joint": "J1",
            "load_case": "DEAD",
            "step_type": "",
            "step": 0,
            "f1_kN": 10.0,
            "f2_kN": 0.0,
            "f3_kN": 500.0,
            "m1_kNm": 0.0,
            "m2_kNm": 40.0,
            "m3_kNm": 0.0,
        },
        {
            "joint": "J1",
            "load_case": "LIVE",
            "step_type": "",
            "step": 0,
            "f1_kN": 0.0,
            "f2_kN": 0.0,
            "f3_kN": 300.0,
            "m1_kNm": 0.0,
            "m2_kNm": 0.0,
            "m3_kNm": 0.0,
        },
        {
            "joint": "J1",
            "load_case": "S1",
            "step_type": "",
            "step": 0,
            "f1_kN": 10.0,
            "f2_kN": 0.0,
            "f3_kN": 576.0,
            "m1_kNm": 0.0,
            "m2_kNm": 50.0,
            "m3_kNm": 0.0,
        },
        {
            "joint": "J1",
            "load_case": "U1",
            "step_type": "",
            "step": 0,
            "f1_kN": 0.0,
            "f2_kN": 0.0,
            "f3_kN": 800.0,
            "m1_kNm": 0.0,
            "m2_kNm": 0.0,
            "m3_kNm": 0.0,
        },
    ]
    return {
        "model_open": True,
        "model_path": str(model_path),
        "has_results": True,
        "analysis_current": True,
        "units": "kN_m_C",
        "units_verified": True,
        "stories": [
            {
                "name": "S1",
                "elevation_mm": 0.0,
                "height_mm": 3500.0,
                "is_master": True,
                "similar_to": "",
                "splice_above": False,
                "splice_height_mm": 0.0,
            },
            {
                "name": "S2",
                "elevation_mm": 3500.0,
                "height_mm": 3500.0,
                "is_master": False,
                "similar_to": "S1",
                "splice_above": False,
                "splice_height_mm": 0.0,
            },
            {
                "name": "S3",
                "elevation_mm": 7000.0,
                "height_mm": 3500.0,
                "is_master": False,
                "similar_to": "S1",
                "splice_above": False,
                "splice_height_mm": 0.0,
            },
        ],
        "grids": [
            {
                "name": "G1",
                "type": "Cartesian",
                "origin_x_mm": 0.0,
                "origin_y_mm": 0.0,
                "rotation_deg": 0.0,
                "x_lines": [
                    {"id": "A", "axis": "X", "ordinate_mm": 0.0, "visible": True, "bubble_loc": "End"},
                    {"id": "B", "axis": "X", "ordinate_mm": 6000.0, "visible": True, "bubble_loc": "End"},
                ],
                "y_lines": [
                    {"id": "1", "axis": "Y", "ordinate_mm": 0.0, "visible": True, "bubble_loc": "End"},
                    {"id": "2", "axis": "Y", "ordinate_mm": 5000.0, "visible": True, "bubble_loc": "End"},
                ],
                "general_lines_count": 0,
            }
        ],
        "joints": joints,
        "frames": [
            {
                "name": "F1",
                "point1": "J1",
                "point2": "J3",
                "section": "C40x40",
                "label": "C1",
                "story": "S1",
                "design_orientation": "Column",
            }
        ],
        "areas": [],
        "frame_sections": [
            {"name": "C40x40", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 400.0, "b": 400.0}}
        ],
        "area_sections": [],
        "materials": [
            {
                "name": "C30",
                "type": "Concrete",
                "e_MPa": 30000.0,
                "poisson": 0.2,
                "unit_weight_kN_m3": 25.0,
                "fc_MPa": 30.0,
            }
        ],
        "load_patterns": [
            {"name": "DEAD", "type": "Dead", "self_weight": 1.0},
            {"name": "LIVE", "type": "Live", "self_weight": 0.0},
        ],
        "load_cases": [
            {"name": "DEAD", "type": "LinearStatic"},
            {"name": "LIVE", "type": "LinearStatic"},
        ],
        "load_combos": [
            {"name": "S1", "type": "linear_add", "items": [{"kind": "case", "name": "DEAD", "factor": 1.0}]},
            {
                "name": "U1",
                "type": "linear_add",
                "items": [
                    {"kind": "case", "name": "DEAD", "factor": 1.2},
                    {"kind": "case", "name": "LIVE", "factor": 1.6},
                ],
            },
        ],
        "assigned_loads": [],
        "results": {"etabs_get_joint_reactions": reactions},
    }


def _safe_seed() -> dict[str, object]:
    """One synthetic SAFE footing model: points P1/P2, patterns and cases DEAD/LIVE, no combinations yet.

    The workflow defines S1/U1 itself; the seeded soil-pressure row is read under S1 after its analysis and
    the seeded base reactions are read under the transferred patterns DEAD/LIVE.
    """
    return {
        "joints": [
            {"name": "P1", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0},
            {"name": "P2", "x_mm": 6000.0, "y_mm": 0.0, "z_mm": 0.0},
        ],
        "patterns": [
            {"name": "DEAD", "pattern_type": "Dead", "self_weight_ratio": 0.0},
            {"name": "LIVE", "pattern_type": "Live", "self_weight_ratio": 0.0},
        ],
        "cases": [
            {"name": "DEAD", "case_type": "LinearStatic", "sub_type": 1, "design_type": 1, "auto": False},
            {"name": "LIVE", "case_type": "LinearStatic", "sub_type": 1, "design_type": 1, "auto": False},
        ],
        "combos": [],
        "assigned": [],
        "soil_pressures": [
            {
                "area": "A1",
                "joint": "P1",
                "spring": "SOIL",
                "load_case": "S1",
                "step_type": "",
                "step_num": 0.0,
                "ks_kN_m3": 20000.0,
                "u3_mm": -12.5,
                "nonlinearity": "compression_only",
            }
        ],
        "base_reactions": {
            "centroid_x_mm": 0.0,
            "centroid_y_mm": 0.0,
            "centroid_z_mm": 0.0,
            "items": [
                {
                    "load_case": "DEAD",
                    "step_type": "",
                    "step_num": 0.0,
                    "fx_kN": 0.0,
                    "fy_kN": 0.0,
                    "fz_kN": 503.0,
                    "mx_kNm": 0.0,
                    "my_kNm": 0.0,
                    "mz_kNm": 0.0,
                },
                {
                    "load_case": "LIVE",
                    "step_type": "",
                    "step_num": 0.0,
                    "fx_kN": 0.0,
                    "fy_kN": 0.0,
                    "fz_kN": 301.8,
                    "mx_kNm": 0.0,
                    "my_kNm": 0.0,
                    "mz_kNm": 0.0,
                },
            ],
        },
    }


def _second_interpreter() -> str:
    """A second interpreter file of the same environment, as the multi-section port tests pair them.

    One executable carries one build pin in a configuration (spec 0008 AC1), while each adapter's build
    check compares its section pin with its own allowlist commit; the two fakes therefore launch through two
    distinct interpreter files. `workflow._interpreters.second_interpreter` picks it on every platform: on
    Linux `sys.executable` is often `python3` itself, so a fixed `python3` sibling was the same path there.
    """
    from workflow._interpreters import second_interpreter

    return str(second_interpreter())


def _toml_string(value: str) -> str:
    """One TOML basic string: JSON string syntax is a subset for the paths and tokens written here."""
    return json.dumps(value)


def _harness_toml(workspace_dir: Path, etabs_control: Path, safe_control: Path) -> str:
    """The walk's `harness.toml`: the two fake server sections, `[calc]` and the host-program tables.

    Nothing else is needed to start: `[providers.*]` may stay absent (no decision provider is configured, so
    the footing points run on their rules and the engineer's answers), and model routing needs no
    `[model_servers]` override because `.EDB` and `.FDB` are claimed by one section each.
    """
    python = sys.executable
    lines = [
        "# Synthetic footing walk (lane 18 P3): real fake server processes, never a host program.",
        "# Every seeded value behind the control files is a synthetic test input; see footing_walk.py.",
        "",
        "[engine]",
        'engineer = "engineer:test"',
        "",
        "[calc]",
        "max_items = 10000",
        "",
        "[servers.etabs_mcp]",
        'adapter = "etabs-mcp"',
        f"command = {_toml_string(python)}",
        "args = ["
        + ", ".join(
            _toml_string(arg)
            for arg in (
                str(ETABS_FAKE),
                "--toolsets",
                "core,read,results,file,define,edit,loads,analysis,tables,host_design",
                "--host-mode",
                "attach",
                "--host-instance",
                str(ETABS_PID),
                "--include-unverified",
                "--timeout-fast",
                "10",
                "--timeout-normal",
                "60",
                "--timeout-long",
                "7200",
            )
        )
        + "]",
        f"env = {{ETABS_MCP_FAKE_CONTROL = {_toml_string(str(etabs_control))}}}",
        "audit_log = false",
        "client_grace_s = 5",
        "max_restarts_per_run = 1",
        "shutdown_grace_s = 5",
        "build = {server_commit = "
        f'"{ETABS_COMMIT}", uv_lock_sha256 = "{ETABS_UV_LOCK_SHA256}", version = "{SERVER_VERSION}"'
        "}",
        'host_key = "etabs"',
        'product = "ETABS"',
        "",
        "[servers.etabs_mcp.roles.main]",
        'classes = ["session", "call", "long"]',
        "call_timeout_s = 30",
        "",
        "[servers.safe_mcp]",
        'adapter = "safe-mcp"',
        f"command = {_toml_string(_second_interpreter())}",
        "args = ["
        + ", ".join(
            _toml_string(arg)
            for arg in (
                str(SAFE_FAKE),
                "--toolsets",
                "core,read,file,define,edit,loads,analysis,results,tables",
                "--host-mode",
                "launch",
                "--include-unverified",
                "--timeout-fast",
                "5",
                "--timeout-normal",
                "30",
                "--timeout-long",
                "60",
                "--workspace",
                str(workspace_dir),
                "--plans-dir",
                str(workspace_dir),
            )
        )
        + "]",
        f"env = {{SAFE_MCP_FAKE_CONTROL = {_toml_string(str(safe_control))}}}",
        "audit_log = false",
        "client_grace_s = 5",
        "max_restarts_per_run = 1",
        "shutdown_grace_s = 5",
        "build = {server_commit = "
        f'"{SAFE_COMMIT}", uv_lock_sha256 = "{SAFE_UV_LOCK_SHA256}", version = "{SERVER_VERSION}"'
        "}",
        'host_key = "safe"',
        'product = "SAFE"',
        "",
        "[servers.safe_mcp.roles.main]",
        'classes = ["session", "call", "long"]',
        "call_timeout_s = 30",
        "",
        "[host_programs.etabs]",
        'executables = ["ETABS.exe"]',
        "install_dirs = []",
        "",
        "[host_programs.safe]",
        'executables = ["SAFE.exe"]',
        "install_dirs = []",
        "",
    ]
    return "\n".join(lines)


def write(workspace_dir: Path, project_dir: Path) -> Path:
    """Write the walk's workspace and project files; return the `harness.toml` path.

    The workspace holds `harness.toml` and the two fake control files; the project folder holds the two
    synthetic model files the workflow opens (`tower.EDB` and `footing.FDB`, bytes that stand for the models
    the fakes serve in memory, labelled synthetic test input in their first bytes).
    """
    workspace_dir.mkdir(parents=True, exist_ok=True)
    project_dir.mkdir(parents=True, exist_ok=True)
    etabs_control = workspace_dir / ETABS_CONTROL_NAME
    safe_control = workspace_dir / SAFE_CONTROL_NAME
    etabs_control.write_text(
        json.dumps({"faults": [], "attached": True, "seed": _etabs_seed((project_dir / TOWER_NAME).resolve())}),
        encoding="utf-8",
    )
    safe_control.write_text(json.dumps({"faults": [], "seed": {"model": _safe_seed()}}), encoding="utf-8")
    (project_dir / TOWER_NAME).write_bytes(b"synthetic test input: fake ETABS model for the footing walk\n")
    (project_dir / SAFE_MODEL_NAME).write_bytes(b"synthetic test input: fake SAFE model for the footing walk\n")
    config = workspace_dir / "harness.toml"
    config.write_text(_harness_toml(workspace_dir, etabs_control, safe_control), encoding="utf-8", newline="\n")
    return config


def main(argv: list[str] | None = None) -> int:
    """Script entry: `footing_walk.py <workspace_dir> <project_dir>` writes the walk and prints its paths."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: footing_walk.py <workspace_dir> <project_dir>", file=sys.stderr)  # noqa: T201
        return 2
    workspace_dir, project_dir = Path(args[0]), Path(args[1])
    print(write(workspace_dir, project_dir))  # noqa: T201
    print(project_dir)  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
