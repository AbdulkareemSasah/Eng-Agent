"""A fake-server workspace for a shipped workflow, ready for `eng_ui.harness_link.LinkedGateway` (lane 7, lane 22).

`fake_workspace` publishes the wiring of the lane 7 browser walks (walk2/walk3 for `model_edit_cycle`, walk4 for
`column_design`) and of lane 18's isolated-footing walk (`fakes.footing_walk`): it writes a workspace whose
`harness.toml` runs the workflow's server as the harness's own synthetic fake process
(`tests/fakes/sasaah_csi/server.py` resp. `tests/fakes/etabs_mcp/server.py`), seeds the fake's control file and a
synthetic model file, and hands back everything the gateway needs besides the folder itself: the `CliDeps` whose
`port_builder` wires the production adapters with the test inspector that accepts the fake's reported host (a
`harness.toml` alone is not enough: the fake reports the engine's own process as the host, which only the test
inspector accepts), the `run_input` naming the model with `visible_host` off, and the synthetic design basis
(values as screen text, sections confirmed) to pass to `start_run`. No host program is started: the "host" is the
engine process itself, as the fakes report it.

Import it from eng-harness tests as `fakes.workspaces`. Eng-ui's harness tests cannot reach `tests/fakes` on
`sys.path` by default (only eng-harness's own pytest config puts `tests` there), so they add this package's
`tests` folder to `sys.path` first (see `packages/eng-ui/tests/test_harness_runs.py`); the launchers did the same.

Every value seeded here is synthetic test data, as in the stands it is copied from (`workflow/edit_cycle`,
`workflow/column_design` and `workflow/footing` conftests); re-calling `fake_workspace` on a folder re-seeds its
control file.

Units: none. Errors: `ValueError` for a workflow with no fake workspace (only `model_edit_cycle`,
`column_design` and `isolated_footing_design` have one) or an unsupported `lang`; the harness's config errors
when the written `harness.toml` does not load.
"""

import hashlib
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from eng_contract.ids import Clock, IdSource
from eng_contract.store import ResultStore, Workspace
from workflow.adapters.test_etabs_session_ops import COMMIT
from workflow.adapters.test_multi_section_ports import _inspector as _combined_inspector
from workflow.adapters.test_readback import _seeded
from workflow.column_design.conftest import MODEL_KEY
from workflow.column_design.conftest import _seed as _column_seed
from workflow.edit_cycle.conftest import VALUES
from workflow.footing.conftest import BASIS_VALUES as _FOOTING_BASIS_VALUES
from workflow.footing.conftest import WORKFLOW_BASIS as _FOOTING_WORKFLOW_BASIS

from eng_harness.adapters import build_ports
from eng_harness.adapters.csi import csi_allowlist
from eng_harness.cli import CliDeps
from eng_harness.ports import RunClass
from eng_harness.runs import HarnessConfig, load_config
from eng_harness.servers import servers_config
from eng_harness.servers._platform import platform_inspector, platform_launcher
from fakes import footing_walk
from fakes.sasaah_csi.wiring import Inspector

__all__ = ["FakeWorkspace", "fake_workspace"]

FAKES = Path(__file__).resolve().parent
ENGINEER = "Test Engineer"
# The synthetic basis of the column scenario beyond `VALUES` (workflow/column_design/conftest.column_stand).
_COLUMN_VALUES: dict[str, tuple[Any, str | None]] = {
    "materials.concrete_fc_MPa": (30.0, "MPa"),
    "materials.rebar_fy_MPa": (420.0, "MPa"),
    "columns.effective_length_factor_ratio": (1.0, "1"),
    "modeling.section_increment_mm": (50.0, "mm"),
    "modeling.section_rounding": ("up", None),
    "attempts.column_inputs": (2, None),
    # Synthetic: the column hand-edit script needs four cycles (revise, hand edit, revise, accept).
    "attempts.cycles": (6, None),
}
_ETABS_TOOLSETS = "core,read,results,file,define,edit,loads,analysis,tables,host_design"


@dataclass(frozen=True)
class FakeWorkspace:
    """One prepared fake workspace: what to pass to `LinkedGateway` and to its `start_run`."""

    workflow: str
    root: Path
    environ: dict[str, str]
    services: CliDeps
    run_input: Callable[[str, str], Mapping[str, Any]]
    model_file: Path
    control: Path
    basis: dict[str, str]
    confirmed: tuple[str, ...]
    lang: str = "ar"
    template: str = "blank@0.1.0"
    safe_control: Path | None = None
    safe_model_file: Path | None = None


def _run_input(_workflow_id: str, model: str) -> dict[str, Any]:
    """The shipped workflows' input: the model file, the host window never shown (no host program runs)."""
    return {"model": model, "visible_host": False}


def _basis(values: Mapping[str, tuple[Any, str | None]]) -> tuple[dict[str, str], tuple[str, ...]]:
    """The synthetic basis as `start_run` takes it: values as screen text, every section confirmed."""
    texts = {path: value if isinstance(value, str) else json.dumps(value) for path, (value, _unit) in values.items()}
    confirmed = tuple(dict.fromkeys(path.partition(".")[0] for path in values))
    return texts, confirmed


def _harness_toml(root: Path, sections: str) -> Path:
    """Write `harness.toml` (engineer, calc ceiling, then `sections`) into `root` and check the harness loads it."""
    path = root / "harness.toml"
    path.write_text(
        f'[engine]\nengineer = "{ENGINEER}"\n\n[calc]\nmax_items = 10000\n\n{sections}',
        encoding="utf-8",
    )
    load_config(path)  # fail fast here, not mid-run
    return path


def _csi_workspace(workflow: str, root: Path, lang: str) -> FakeWorkspace:
    """`model_edit_cycle` over the sasaah-csi-mcp fake, seeded like the edit-cycle stand (walk2/walk3 wiring)."""
    _seeded(root / "control.json")
    control = root / "control.json"
    data = json.loads(control.read_text(encoding="utf-8"))
    data["persist_model"] = True
    data["seed"]["frame_sections"] = [{"name": "C30"}, {"name": "C40"}]
    data["seed"]["area_sections"] = [{"name": "SL", "type": "slab"}, {"name": "SL20", "type": "slab"}]
    seed = data.setdefault("seed", {})
    results = seed.setdefault("results", {})
    results["csi_results_story_drifts"] = [
        {"story": "S1", "case": "C1", "direction": "X", "drift": 0.004, "label": "J1", "x": 0.0, "y": 0.0, "z": 3.0}
    ]
    seed["design_results"] = {
        "steel": [{"frame": "F1", "ratio": 0.5, "ratio_type": "PMM", "location": 0.0, "combo": "C1"}]
    }
    seed.setdefault("tables", {})["Analysis Messages"] = []
    control.write_text(json.dumps(data), encoding="utf-8")

    model = root / "original.EDB"
    model.write_bytes(b"synthetic model")

    exe = Path(sys.executable)
    digest = hashlib.file_digest(exe.open("rb"), "sha256").hexdigest()
    server_py = FAKES / "sasaah_csi" / "server.py"
    _harness_toml(
        root,
        f"""[servers.csi]
adapter = "sasaah-csi-mcp"
command = "{exe.as_posix()}"
args = ["{server_py.as_posix()}", "--disable-script"]
host_key = "csi"
product = "ETABS"
client_grace_s = 5
shutdown_grace_s = 5
max_restarts_per_run = 1

[servers.csi.env]
SASAAH_CSI_FAKE_CONTROL = "{control.as_posix()}"

[servers.csi.build]
sasaah_commit = "{csi_allowlist().sasaah_commit}"
exe_sha256 = "{digest}"

[servers.csi.roles.main]
classes = ["session", "call"]
call_timeout_s = 30

[servers.csi.roles.long]
classes = ["long"]
call_timeout_s = 30

[host_programs.etabs]
executables = ["ETABS.exe"]
install_dirs = []
""",
    )

    def port_builder(
        config: HarnessConfig, workspace: Workspace, store: ResultStore, run_folder: Callable[[], Path],
        clock: Clock, ids: IdSource, *, files: Mapping[str, Path], visible: bool,
    ) -> Any:  # fmt: skip
        servers = servers_config(
            {
                "servers": config.servers,
                "cli_tools": config.cli_tools,
                "host_programs": config.host_programs,
                "model_servers": config.model_servers,
            }
        )
        picked = next(iter(files.values()), model)
        mapping = {"m": picked, picked.name: picked, str(picked): picked}
        return build_ports(
            servers,
            workspace,
            store,
            run_folder(),
            clock,
            ids,
            inspector=Inspector(control),
            launcher=platform_launcher(platform_inspector()),
            lock_dir=workspace.root / "host-locks",
            files=mapping,
            visible=visible,
        )

    basis, confirmed = _basis(VALUES)
    return FakeWorkspace(
        workflow=workflow,
        root=root,
        environ={"ENG_WORKSPACE": str(root)},
        services=CliDeps(port_builder=port_builder),
        run_input=_run_input,
        model_file=model,
        control=control,
        basis=basis,
        confirmed=confirmed,
        lang=lang,
    )


class _EtabsPorts:
    """The column stand's etabs-mcp ports over the services' workspace, store, clock and ids (walk4 wiring)."""

    def __init__(
        self, root: Path, control: Path, model: Path, workspace: Workspace, store: ResultStore,
        run_folder: Callable[[], Path], clock: Clock, ids: IdSource, files: Mapping[str, Path],
    ) -> None:  # fmt: skip
        self.root, self.control, self.model = root, control, model
        self.workspace, self.store, self.run_folder = workspace, store, run_folder
        self.clock, self.ids, self.files = clock, ids, files
        self.manager: Any = None

    async def __aenter__(self) -> Any:
        from eng_contract.store import ModelStateStore
        from workflow.adapters.test_etabs_session_ops import EtabsInspector, _etabs_config, _launched, _StartSpy
        from workflow.edit_cycle.test_etabs_cycle import _host_call, _live_binder, _wired_port
        from workflow.test_etabs_cycle import _CycleReader

        from eng_harness.adapters._identity import IdentityStore
        from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation
        from eng_harness.servers import ServerManager
        from eng_harness.servers._hostlock import HostLocks
        from eng_harness.servers._procinfo import ProcessIdentity

        # Seed only when no model was persisted yet: a live run's fake state must survive a resume's re-entry.
        existing = json.loads(self.control.read_text(encoding="utf-8")) if self.control.exists() else {}
        if "model" not in existing:
            self.control.write_text(
                json.dumps({"faults": [], "seed": _column_seed(), "persist_model": True}), encoding="utf-8"
            )
        server_ws = self.root / "srvws"
        config = _etabs_config(
            self.control, "--toolsets", _ETABS_TOOLSETS, "--host-mode", "launch", "--workspace", str(server_ws)
        )
        inspector = EtabsInspector()
        spy = _StartSpy(platform_launcher(platform_inspector()))
        # The servers' own dir stays outside the run folder, as in the stands: the engine refuses a run id
        # whose folder already exists.
        ports_dir = self.root / "ports"
        manager = ServerManager(config, ports_dir, launcher=spy, check={"etabs_mcp": etabs_build_expectation()})
        self.manager = manager
        await manager.__aenter__()
        identity = IdentityStore(
            workspace=self.workspace,
            states=ModelStateStore(self.workspace, self.clock),
            ids=self.ids,
        )
        run_dir = self.run_folder()
        original = (
            self.files.get(MODEL_KEY) or self.files.get(self.model.name) or next(iter(self.files.values()), self.model)
        )
        host_port = EtabsHostPort(
            identity=identity,
            sessions=manager,
            inspector=inspector,
            locks=HostLocks(
                self.root / "locks",
                run_id=run_dir.name,
                engine=ProcessIdentity(os.getpid(), "t0", "python"),
                clock=self.clock,
            ),
            clock=self.clock,
            ids=self.ids,
            run_dir=ports_dir,
            files={MODEL_KEY: original, f"{MODEL_KEY}@copy": run_dir / "copies" / MODEL_KEY},
            config=config.servers["etabs_mcp"],
            reader=_CycleReader(
                identity, self.ids, call=_host_call(manager, self.ids), store=self.store, clock=self.clock
            ),
        )
        await _launched(self.root, host_port, manager, spy, self.control, inspector, server_ws)
        await host_port.open_original(MODEL_KEY)
        stand = SimpleNamespace(store=self.store, clock=self.clock, ids=self.ids, run_dir=run_dir)
        tool_port = _wired_port(stand, manager, config, host_port, _live_binder(identity, host_port, MODEL_KEY))
        return SimpleNamespace(tool_port=tool_port, host_port=host_port)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.manager is not None:
            await self.manager.__aexit__(exc_type, exc, tb)


def _etabs_workspace(workflow: str, root: Path, lang: str) -> FakeWorkspace:
    """`column_design` over the etabs-mcp fake process, seeded like the column stand (walk4 wiring)."""
    control = root / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": _column_seed(), "persist_model": True}), encoding="utf-8")

    model = root / MODEL_KEY
    model.write_bytes(b"synthetic model")

    exe = Path(sys.executable)
    fake_py = FAKES / "etabs_mcp" / "server.py"
    server_ws = root / "srvws"
    _harness_toml(
        root,
        f"""[servers.etabs_mcp]
adapter = "etabs-mcp"
command = "{exe.as_posix()}"
args = ["{fake_py.as_posix()}", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200",
        "--toolsets", "{_ETABS_TOOLSETS}", "--host-mode", "launch", "--workspace", "{server_ws.as_posix()}"]
host_key = "etabs"
client_grace_s = 5
shutdown_grace_s = 5
max_restarts_per_run = 1
audit_log = false

[servers.etabs_mcp.env]
ETABS_MCP_FAKE_CONTROL = "{control.as_posix()}"

[servers.etabs_mcp.build]
server_commit = "{COMMIT}"
uv_lock_sha256 = "{"1" * 64}"
version = "0.1.0"

[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30

[host_programs.etabs]
executables = ["ETABS.exe"]
install_dirs = []
""",
    )

    def port_builder(
        config: HarnessConfig, workspace: Workspace, store: ResultStore, run_folder: Callable[[], Path],
        clock: Clock, ids: IdSource, *, files: Mapping[str, Path], visible: bool,
    ) -> Any:  # fmt: skip
        return _EtabsPorts(root, control, model, workspace, store, run_folder, clock, ids, files)

    basis, confirmed = _basis({**VALUES, **_COLUMN_VALUES})
    return FakeWorkspace(
        workflow=workflow,
        root=root,
        environ={"ENG_WORKSPACE": str(root)},
        services=CliDeps(port_builder=port_builder),
        run_input=_run_input,
        model_file=model,
        control=control,
        basis=basis,
        confirmed=confirmed,
        lang=lang,
    )


def _footing_calc_factory(
    config: HarnessConfig, workspace: Workspace, store: ResultStore, run_class: RunClass, clock: Clock, ids: IdSource
) -> Any:
    """The footing stand's calc port (lane 18's walk): the shipped calcs plus the ACI pack through `CodePackRoute`,
    which the production calc factory does not carry yet."""
    del config, workspace
    from structural_codes.pack import Registry as PackRegistry

    from eng_harness._calc._approvals import ApprovalsFile
    from eng_harness._calc._code_packs import FOOTING_CHECK_IDS, CodePackRoute
    from eng_harness._calc._port import CalcSettings, HarnessCalcPort
    from eng_harness.calcs import REGISTRY
    from eng_harness.calcs.footing.layout import BASIS_FIELDS as LAYOUT_FIELDS
    from eng_harness.calcs.footing.plan_size import BASIS_FIELDS as PLAN_FIELDS
    from eng_harness.calcs.footing.resize import BASIS_FIELDS as RESIZE_FIELDS
    from eng_harness.calcs.footing.schedule import BASIS_FIELDS as SCHEDULE_FIELDS

    route = CodePackRoute(
        PackRegistry.discover(),
        store,
        max_items=10_000,
        run_class=run_class,
        clock=clock,
        ids=ids,
        allowed=frozenset(FOOTING_CHECK_IDS),
    )
    return HarnessCalcPort(
        REGISTRY,
        ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
        store,
        CalcSettings(max_items=10_000),
        run_class,
        clock,
        ids,
        basis_fields={
            "harness.footing_plan_size": PLAN_FIELDS,
            "harness.footing_layout": LAYOUT_FIELDS,
            "harness.footing_resize": RESIZE_FIELDS,
            "harness.footing_schedule": SCHEDULE_FIELDS,
        },
        code_packs=route,
    )


def _footing_workspace(workflow: str, root: Path, lang: str) -> FakeWorkspace:
    """`isolated_footing_design` over the etabs-mcp and safe-mcp fake processes, as lane 18's footing walk lays
    them out (`fakes.footing_walk.write`): the workspace holds `harness.toml` and both seeded controls, the
    project folder beside it (`root/project`) holds `tower.EDB` and `footing.FDB`."""
    project = root / "project"
    footing_walk.write(root, project)
    control = root / footing_walk.ETABS_CONTROL_NAME
    safe_control = root / footing_walk.SAFE_CONTROL_NAME
    model = project / footing_walk.TOWER_NAME
    safe_model = project / footing_walk.SAFE_MODEL_NAME

    def port_builder(
        config: HarnessConfig, workspace: Workspace, store: ResultStore, run_folder: Callable[[], Path],
        clock: Clock, ids: IdSource, *, files: Mapping[str, Path], visible: bool,
    ) -> Any:  # fmt: skip
        servers = servers_config(
            {
                "servers": config.servers,
                "cli_tools": config.cli_tools,
                "host_programs": config.host_programs,
                "model_servers": config.model_servers,
            }
        )
        return build_ports(
            servers,
            workspace,
            store,
            run_folder(),
            clock,
            ids,
            inspector=_combined_inspector(safe_control),
            launcher=platform_launcher(platform_inspector()),
            lock_dir=workspace.root / "host-locks",
            files=files,
            visible=visible,
        )

    def run_input(_workflow_id: str, model_file: str) -> dict[str, Any]:
        """The footing input: the ETABS model named by the caller and the walk's SAFE model; the workflow has no
        `visible_host` field, so none is sent."""
        return {"model": model_file, "safe_model": str(safe_model)}

    values = {**_FOOTING_BASIS_VALUES, **_FOOTING_WORKFLOW_BASIS, "safe.cross_check": ("loads_and_analysis", None)}
    basis, confirmed = _basis(values)
    return FakeWorkspace(
        workflow=workflow,
        root=root,
        environ={"ENG_WORKSPACE": str(root)},
        services=CliDeps(port_builder=port_builder, calc_port_factory=_footing_calc_factory),
        run_input=run_input,
        model_file=model,
        control=control,
        basis=basis,
        confirmed=confirmed,
        lang=lang,
        safe_control=safe_control,
        safe_model_file=safe_model,
    )


def fake_workspace(workflow: str, root: Path, *, lang: str = "ar") -> FakeWorkspace:
    """Write the fake workspace of `workflow` into `root` (created if needed) and hand back its `FakeWorkspace`.

    `model_edit_cycle` runs over the sasaah-csi-mcp fake, `column_design` over the etabs-mcp process fake and
    `isolated_footing_design` over the etabs-mcp and safe-mcp process fakes of `fakes.footing_walk`; no other
    shipped workflow has a server-process fake. `lang` ("ar" by default) is the interface language the caller
    walks the run in; it is kept on the result for the caller's screens and changes nothing here.

    Raises:
        ValueError: `workflow` has no fake workspace, or `lang` is neither "ar" nor "en".
    """
    if lang not in ("ar", "en"):
        raise ValueError(f"unsupported lang {lang!r}: the fake workspace is walked in 'ar' or 'en'")
    root.mkdir(parents=True, exist_ok=True)
    if workflow == "model_edit_cycle":
        return _csi_workspace(workflow, root, lang)
    if workflow == "column_design":
        return _etabs_workspace(workflow, root, lang)
    if workflow == "isolated_footing_design":
        return _footing_workspace(workflow, root, lang)
    raise ValueError(
        "no fake workspace for workflow "
        f"{workflow!r}: only 'model_edit_cycle', 'column_design' and 'isolated_footing_design' run over a fake"
    )
