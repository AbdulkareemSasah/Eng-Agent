"""`harness.toml` server and tool sections (plan 0002 T1, T20; spec 0002 AC1 to AC3, AC40, section 4.2)."""

import tomllib
from pathlib import Path

import pytest

from eng_harness.servers import ConfigError, ServersConfig, load_servers_config, servers_config

COMMIT = "a" * 40
SHA = "b" * 64

FULL = f"""
[engine]
anything = "owned by spec 0006, ignored here"

[servers.csi]
adapter = "sasaah-csi-mcp"
command = "/opt/sasaah/sasaah-csi-mcp"
args = ["--disable-script"]
env = {{ EXTRA = "1" }}
toolsets = []
client_grace_s = 15
max_restarts_per_run = 2
shutdown_grace_s = 7
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}", server_info_version = "1.2" }}
host_key = "csi"
product = "ETABS"
mcp_mode = "legacy"
audit_log = false

[servers.csi.roles.main]
classes = ["session", "call"]
call_timeout_s = 30

[servers.csi.roles.long]
classes = ["long"]
call_timeout_s = 900

[host_programs.etabs]
executables = ["ETABS.exe"]
install_dirs = ["/opt/etabs"]

[cli_tools."dxf-prep/prepare"]
shell = "/usr/bin/pwsh"
script = "/opt/tools/dxf-prep/prepare.ps1"
inputs = ["dxf"]
outputs = ["out.json"]
timeout_s = 60
build_artifacts = [{{ path = "/opt/tools/prep", sha256 = "{SHA}" }}]
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "harness.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _minimal(extra_args: str = '"--disable-script"', extra: str = "") -> str:
    return f"""
[servers.csi]
adapter = "sasaah-csi-mcp"
command = "/opt/x"
args = [{extra_args}]
client_grace_s = 5
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}" }}
host_key = "csi"
product = "ETABS"
{extra}
[servers.csi.roles.main]
classes = ["call"]
call_timeout_s = 10
"""


def _without(text: str, line_start: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.startswith(line_start))


def test_load_full(tmp_path: Path) -> None:
    config = load_servers_config(_write(tmp_path, FULL))
    assert isinstance(config, ServersConfig)
    server = config.servers["csi"]
    assert server.command == "/opt/sasaah/sasaah-csi-mcp"
    assert server.args == ("--disable-script",)
    assert dict(server.env) == {"EXTRA": "1"}
    assert server.toolsets == ()
    assert server.client_grace_s == 15
    assert (server.max_restarts_per_run, server.shutdown_grace_s) == (2, 7)
    assert server.build.sasaah_commit == COMMIT
    assert server.build.exe_sha256 == SHA
    assert server.build.server_info_version == "1.2"
    assert (server.host_key, server.mcp_mode, server.audit_log) == ("csi", "legacy", False)
    assert server.roles["main"].classes == ("session", "call")
    assert server.roles["main"].call_timeout_s == 30
    assert server.roles["long"].call_timeout_s == 900
    assert config.host_programs["etabs"].executables == ("ETABS.exe",)
    tool = config.cli_tools["dxf-prep/prepare"]
    assert (tool.shell, tool.script, tool.timeout_s) == ("/usr/bin/pwsh", "/opt/tools/dxf-prep/prepare.ps1", 60)
    assert (tool.inputs, tool.outputs) == (("dxf",), ("out.json",))
    assert tool.build_artifacts[0].path == "/opt/tools/prep"
    assert tool.build_artifacts[0].sha256 == SHA


def test_defaults_for_software_settings(tmp_path: Path) -> None:
    server = load_servers_config(_write(tmp_path, _minimal())).servers["csi"]
    assert (server.max_restarts_per_run, server.shutdown_grace_s) == (1, 10)
    assert (server.audit_log, server.mcp_mode, server.route) == (True, "legacy", None)
    assert (server.secret_env, server.tool_fingerprint_pin) == ((), None)


def test_secret_env_names_load_and_a_fingerprint_pin_loads(tmp_path: Path) -> None:
    pin = "f" * 64
    server = load_servers_config(
        _write(tmp_path, _minimal(extra=f'secret_env = ["LICENSE_TOKEN"]\ntool_fingerprint_pin = "{pin}"\n'))
    ).servers["csi"]
    assert server.secret_env == ("LICENSE_TOKEN",)  # names only: the values live in the credential store
    assert server.tool_fingerprint_pin == pin


def test_a_variable_in_both_env_and_secret_env_is_refused(tmp_path: Path) -> None:
    text = _minimal(extra='env = { EXTRA = "1" }\nsecret_env = ["EXTRA"]\n')
    with pytest.raises(ConfigError, match="either plain \\(in env\\) or secret"):
        load_servers_config(_write(tmp_path, text))


def test_a_bad_secret_name_and_a_bad_fingerprint_pin_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not a valid environment variable name"):
        load_servers_config(_write(tmp_path, _minimal(extra='secret_env = ["bad name"]\n')))
    with pytest.raises(ConfigError, match="tool_fingerprint_pin"):
        load_servers_config(_write(tmp_path, _minimal(extra='tool_fingerprint_pin = "zz"\n')))


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (_without(_minimal(), "client_grace_s"), "client_grace_s"),
        (_without(_minimal(), "call_timeout_s"), "call_timeout_s"),
        (_minimal().replace("client_grace_s = 5", "client_grace_s = 0"), "client_grace_s"),
        (_minimal().replace("call_timeout_s = 10", 'call_timeout_s = "10"'), "call_timeout_s"),
        (_minimal().replace("call_timeout_s = 10", "call_timeout_s = 1.5"), "call_timeout_s"),
        (_without(FULL, "timeout_s"), "timeout_s"),
    ],
)
def test_timeouts_required(tmp_path: Path, text: str, key: str) -> None:
    with pytest.raises(ConfigError, match=key):
        load_servers_config(_write(tmp_path, text))


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (_minimal('"--disable-script", "--enable-script"'), "args"),
        (_minimal('"--disable-script", "--enable-generic-invoke"'), "args"),
        (_minimal('"--disable-script", "--allow-attached-writes"'), "args"),
        (_minimal('"--disable-script", "--read-only"'), "args"),
        (_minimal('"--disable-script", "--read-only=true"'), "args"),
        (_minimal('"--disable-script", "--call-timeout-sec", "5"'), "args"),
        (_minimal('"--disable-script", "--audit-log"'), "args"),
        (_minimal('"--other"'), "--disable-script"),
        (_minimal(extra='env = { SASAAH_CSI_ENABLE_SCRIPT = "0" }'), "SASAAH_CSI_ENABLE_SCRIPT"),
        (_minimal(extra='env = { SASAAH_CSI_DISABLE_SCRIPT = "false" }'), "SASAAH_CSI_DISABLE_SCRIPT"),
        (_minimal(extra='env = { SASAAH_CSI_CALL_TIMEOUT_SEC = "5" }'), "SASAAH_CSI_CALL_TIMEOUT_SEC"),
        (_minimal(extra='env = { sasaah_csi_enable_script = "1" }'), "SASAAH_CSI_ENABLE_SCRIPT"),
        (_minimal(extra='env = { Sasaah_Csi_Disable_Script = "false" }'), "SASAAH_CSI_DISABLE_SCRIPT"),
        (_minimal(extra='env = { sasaah_csi_call_timeout_sec = "5" }'), "SASAAH_CSI_CALL_TIMEOUT_SEC"),
        (
            _minimal(extra='env = { sasaah_csi_disable_script = "false", SASAAH_CSI_DISABLE_SCRIPT = "true" }'),
            "SASAAH_CSI_DISABLE_SCRIPT",
        ),
        (_minimal(extra='toolsets = ["csi_run_script"]'), "toolsets"),
        (_minimal(extra='toolsets = ["csi_db_tables_apply"]'), "toolsets"),
    ],
)
def test_forbidden_options(tmp_path: Path, text: str, key: str) -> None:
    with pytest.raises(ConfigError, match=key):
        load_servers_config(_write(tmp_path, text))


def test_disable_script_env_true_allowed(tmp_path: Path) -> None:
    text = _minimal(extra='env = { SASAAH_CSI_DISABLE_SCRIPT = "True" }')
    assert load_servers_config(_write(tmp_path, text)).servers["csi"].env["SASAAH_CSI_DISABLE_SCRIPT"] == "True"


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ('command = "/opt/x"', 'command = "relative/x"', "command"),
        (f'exe_sha256 = "{SHA}"', 'exe_sha256 = "zz"', "exe_sha256"),
        (f'sasaah_commit = "{COMMIT}"', 'sasaah_commit = "abc"', "sasaah_commit"),
        ('host_key = "csi"', 'host_key = "csi"\nunknown_key = 1', "unknown_key"),
        ('classes = ["call"]', "classes = []", "classes"),
    ],
)
def test_invalid_values_name_the_key(tmp_path: Path, old: str, new: str, key: str) -> None:
    with pytest.raises(ConfigError, match=key):
        load_servers_config(_write(tmp_path, _minimal().replace(old, new)))


def test_unreadable_and_malformed_files(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"harness\.toml"):
        load_servers_config(tmp_path / "harness.toml")
    with pytest.raises(ConfigError, match=r"harness\.toml"):
        load_servers_config(_write(tmp_path, "[servers\n"))


def test_empty_file_has_no_servers(tmp_path: Path) -> None:
    config = load_servers_config(_write(tmp_path, ""))
    assert (config.servers, config.cli_tools, config.host_programs) == ({}, {}, {})


def _cli(extra: str = "") -> str:
    return f"""
[cli_tools."dxf-prep/prepare"]
shell = "/usr/bin/pwsh"
script = "/opt/tools/prepare.ps1"
timeout_s = 60
{extra}
"""


RECORD = 'release_record = "docs/gaps/dxf-prep.md"'


def test_cli_tools_release_marks(tmp_path: Path) -> None:
    """AC38: unreleased [cli_tools.*] entries are exposed with their records; inconsistent marks are refused."""
    plain = load_servers_config(_write(tmp_path, _cli()))
    assert plain.cli_tools["dxf-prep/prepare"].release == "released"
    assert plain.unreleased_tools() == {}
    marked = load_servers_config(_write(tmp_path, _cli(f'release = "unreleased"\n{RECORD}')))
    assert marked.unreleased_tools() == {"dxf-prep/prepare": "docs/gaps/dxf-prep.md"}
    for extra in (
        'release = "unreleased"',
        f'release = "released"\n{RECORD}',
        RECORD,
        f'release = "draft"\n{RECORD}',
        'release = "unreleased"\nrelease_record = "/records/y.md"',
        'release = "unreleased"\nrelease_record = "../y.md"',
    ):
        with pytest.raises(ConfigError, match="release"):
            load_servers_config(_write(tmp_path, _cli(extra)))


def test_audit_log_flag(tmp_path: Path) -> None:
    """AC40: absent `audit_log` is true; a value that is not a boolean is a ConfigError (section 4.2 rule 5)."""
    assert load_servers_config(_write(tmp_path, _minimal())).servers["csi"].audit_log is True
    off = _minimal(extra="audit_log = false")
    assert load_servers_config(_write(tmp_path, off)).servers["csi"].audit_log is False
    on = _minimal(extra="audit_log = true")
    assert load_servers_config(_write(tmp_path, on)).servers["csi"].audit_log is True
    # Strings and numbers are not booleans, including the ones a lax parser would coerce.
    for value in ('"false"', '"true"', '"yes"', "0", "1", "1.0"):
        with pytest.raises(ConfigError, match="audit_log"):
            load_servers_config(_write(tmp_path, _minimal(extra=f"audit_log = {value}")))


def test_servers_config_from_tables(tmp_path: Path) -> None:
    """AC50: the validation of `load_servers_config` over tables already parsed, with the dotted key of a fault."""
    data = tomllib.loads(FULL)
    assert servers_config(data) == load_servers_config(_write(tmp_path, FULL))
    assert servers_config({"engine": {}}) == ServersConfig()
    broken = tomllib.loads(_minimal(extra="audit_log = 1"))
    with pytest.raises(ConfigError) as caught:
        servers_config(broken)
    assert caught.value.key == "servers.csi.audit_log"


def test_byte_order_mark_accepted(tmp_path: Path) -> None:
    """AC50: a file saved with a UTF-8 byte-order mark reads as the same file without it."""
    path = tmp_path / "harness.toml"
    path.write_bytes(b"\xef\xbb\xbf" + FULL.encode("utf-8"))
    assert load_servers_config(path) == servers_config(tomllib.loads(FULL))


def test_host_program_of_product(tmp_path: Path) -> None:
    """AC50: the entry named by the product in lower case, else a `ConfigError` naming `host_programs.<name>`."""
    config = servers_config(tomllib.loads(FULL))
    assert config.host_program("ETABS") is config.host_programs["etabs"]
    assert config.host_program("etabs").executables == ("ETABS.exe",)
    with pytest.raises(ConfigError) as caught:
        config.host_program("SAP2000")
    assert caught.value.key == "host_programs.sap2000"
    with pytest.raises(ConfigError, match=r"^host_programs\.etabs: "):
        ServersConfig().host_program("Etabs")


def _server(
    name: str, *, product: str | None, host_key: str, command: str = "/opt/sasaah/sasaah-csi-mcp", sha: str = SHA
) -> str:
    """One `[servers.<name>]` section of the CSI adapter with a main role, as the spec 0008 AC1 example."""
    product_line = f'product = "{product}"' if product is not None else ""
    return f"""
[servers.{name}]
adapter = "sasaah-csi-mcp"
command = "{command}"
args = ["--disable-script"]
client_grace_s = 5
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{sha}" }}
host_key = "{host_key}"
{product_line}

[servers.{name}.roles.main]
classes = ["session", "call"]
call_timeout_s = 10
"""


SAFE_PROGRAM = '\n[host_programs.safe]\nexecutables = ["SAFE.exe"]\n'


def test_safe_server_section(tmp_path: Path) -> None:
    """AC1: `[servers.csi_safe]` runs the same executable with its own product, host key, roles and timeouts."""
    safe = _server("csi_safe", product="SAFE", host_key="csi_safe").replace(
        "call_timeout_s = 10", "call_timeout_s = 77"
    )
    text = _server("csi", product="ETABS", host_key="csi") + safe + SAFE_PROGRAM
    config = load_servers_config(_write(tmp_path, text))
    assert set(config.servers) == {"csi", "csi_safe"}
    etabs, safe_server = config.servers["csi"], config.servers["csi_safe"]
    assert (etabs.product, safe_server.product) == ("ETABS", "SAFE")
    assert (etabs.host_key, safe_server.host_key) == ("csi", "csi_safe")
    assert etabs.command == safe_server.command
    assert (etabs.roles["main"].call_timeout_s, safe_server.roles["main"].call_timeout_s) == (10, 77)
    assert config.host_program("SAFE").executables == ("SAFE.exe",)


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (_server("csi", product=None, host_key="csi"), "servers.csi.product"),
        (_server("csi", product="STAAD", host_key="csi"), "servers.csi.product"),
        (_server("csi", product="safe", host_key="csi"), "servers.csi.product"),
        (
            _server("csi", product="ETABS", host_key="shared") + _server("csi_safe", product="SAFE", host_key="shared"),
            "servers.csi_safe.host_key",
        ),
        (
            _server("csi", product="ETABS", host_key="csi")
            + _server("csi_safe", product="SAFE", host_key="csi_safe", sha="c" * 64),
            "servers.csi_safe.build",
        ),
    ],
)
def test_product_and_host_key_rules(tmp_path: Path, text: str, key: str) -> None:
    """AC1: no product, an unknown product, one host key twice, or two pins for one executable name the key."""
    with pytest.raises(ConfigError) as error:
        load_servers_config(_write(tmp_path, text))
    assert error.value.key == key


def _revit() -> str:
    return f"""
[servers.revit]
adapter = "sasaah-revit-mcp"
command = "/opt/revit/server"
pipe_name = "bridge"
client_grace_s = 5
host_key = "revit"
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}", addin_sha256 = ["{SHA}"], addin_paths = ["/a.dll"] }}
[servers.revit.roles.read]
classes = ["session", "call"]
call_timeout_s = 10
[servers.revit.roles.write]
classes = ["attended"]
call_timeout_s = 90
"""


def test_revit_server_section(tmp_path: Path) -> None:
    server = load_servers_config(_write(tmp_path, _revit())).servers["revit"]
    assert server.product == "Revit"
    assert server.pipe_name == "bridge"
    assert server.build.addin_paths == ("/a.dll",)
    assert server.build.addin_sha256 == (SHA,)
    assert server.roles["read"].classes == ("session", "call")
    assert server.roles["write"].classes == ("attended",)
    for before, after, key, match in (
        ('pipe_name = "bridge"', "", "servers.revit.pipe_name", "pipe_name"),
        ('pipe_name = "bridge"', 'pipe_name = "  "', "servers.revit.pipe_name", "pipe_name"),
        ('addin_paths = ["/a.dll"]', 'addin_paths = ["relative"]', "servers.revit.build.addin_paths", "addin_paths"),
        ('addin_sha256 = ["' + SHA + '"]', "addin_sha256 = []", "servers.revit.build.addin_paths", "addin_paths"),
        (
            f'addin_sha256 = ["{SHA}"], addin_paths = ["/a.dll"]',
            "addin_sha256 = [], addin_paths = []",
            "servers.revit.build",
            "addin_paths",
        ),
        ('classes = ["attended"]', 'classes = ["call"]', "servers.revit.roles", "roles"),
        ('classes = ["session", "call"]', 'classes = ["session", "call", "call"]', "servers.revit.roles", "roles"),
        ("call_timeout_s = 90", "", "servers.revit.roles.write.call_timeout_s", "call_timeout_s"),
        ("call_timeout_s = 10", "", "servers.revit.roles.read.call_timeout_s", "call_timeout_s"),
        ("client_grace_s = 5", "", "servers.revit.client_grace_s", "client_grace_s"),
        ('host_key = "revit"', 'host_key = "revit"\nproduct = "ETABS"', "servers.revit.product", "product"),
        (
            '[servers.revit.roles.write]\nclasses = ["attended"]\ncall_timeout_s = 90',
            "",
            "servers.revit.roles",
            "roles",
        ),
    ):
        with pytest.raises(ConfigError, match=match) as caught:
            load_servers_config(_write(tmp_path, _revit().replace(before, after)))
        assert caught.value.key == key
    with pytest.raises(ConfigError, match="product") as caught:
        load_servers_config(_write(tmp_path, _minimal(extra='product = "Revit"').replace('product = "ETABS"\n', "")))
    assert caught.value.key == "servers.csi.product"


def test_revit_forbidden_options(tmp_path: Path) -> None:
    load_servers_config(_write(tmp_path, _revit()))
    for extra, key, match in (
        ('args = ["--enable-send-code"]', "servers.revit.args", "args"),
        ('args = ["--enable-adaptive-bake"]', "servers.revit.args", "args"),
        ('args = ["--cache-send-code-bodies"]', "servers.revit.args", "args"),
        ('args = ["--toolsets=all"]', "servers.revit.args", "args"),
        ('args = ["--toolsets", "all"]', "servers.revit.args", "args"),
        ('args = ["--pipe-name", "p"]', "servers.revit.args", "args"),
        ('args = ["--bridge-timeout-ms", "1000"]', "servers.revit.args", "args"),
        ('args = ["--disable-send-code"]', "servers.revit.args", "args"),
        ('args = ["--disable-adaptive-bake"]', "servers.revit.args", "args"),
        ('args = ["--no-cache-send-code-bodies"]', "servers.revit.args", "args"),
        ('args = ["--read-only"]', "servers.revit.args", "args"),
        ('toolsets = ["destructive"]', "servers.revit.toolsets", "toolsets"),
        ('env = { SASAAH_MCP_TEST = "1" }', "servers.revit.env", "SASAAH_MCP_"),
        ('env = { sasaah_mcp_test = "1" }', "servers.revit.env", "SASAAH_MCP_"),
    ):
        text = _revit().replace('host_key = "revit"', 'host_key = "revit"\n' + extra)
        with pytest.raises(ConfigError, match=match) as caught:
            load_servers_config(_write(tmp_path, text))
        assert caught.value.key == key


IDEA_URL = "http://127.0.0.1:5000"
IDEA_NATIVE = 'route = "native"\naudit_log = false'
IDEA_REST = f'route = "rest"\nservice_url = "{IDEA_URL}"\naudit_log = false'
IDEA_SECOND_ROLE = '[servers.idea.roles.long]\nclasses = ["long"]\ncall_timeout_s = 20'


def _idea(*, args: str = '"--disable-script"', extra: str = IDEA_NATIVE, roles: str = "") -> str:
    """A `[servers.idea]` section of spec 0014 section 4.2; `extra` holds the section's own keys."""
    return f"""
[servers.idea]
adapter = "sasaah-idea-mcp"
command = "/opt/x"
args = [{args}]
client_grace_s = 5
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}" }}
host_key = "idea"
{extra}
[servers.idea.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
{roles}
"""


def test_idea_server_section(tmp_path: Path) -> None:
    """Spec 0014 AC1: the IDEA section with one role `main`, a route, a loopback service URL and the timeouts loads."""
    rest_extra = f'{IDEA_REST}\nidea_dir = "/opt/idea"\nenv = {{ EXTRA = "1" }}'
    rest = load_servers_config(_write(tmp_path, _idea(extra=rest_extra))).servers["idea"]
    assert (rest.adapter, rest.product, rest.route, rest.service_url, rest.idea_dir) == (
        "sasaah-idea-mcp",
        "IDEA",
        "rest",
        IDEA_URL,
        "/opt/idea",
    )
    assert (rest.args, rest.audit_log, rest.host_key, dict(rest.env)) == (
        ("--disable-script",),
        False,
        "idea",
        {"EXTRA": "1"},
    )
    assert tuple(rest.roles) == ("main",)
    assert rest.roles["main"].classes == ("session", "call", "long")
    assert rest.roles["main"].call_timeout_s == 10
    native = load_servers_config(_write(tmp_path, _idea())).servers["idea"]
    assert (native.route, native.service_url, native.idea_dir) == ("native", None, None)
    local = _idea(extra=f'{IDEA_NATIVE}\nservice_url = "http://localhost:5000"')
    assert load_servers_config(_write(tmp_path, local)).servers["idea"].service_url == "http://localhost:5000"
    windows = _idea(extra=f'{IDEA_NATIVE}\nidea_dir = "C:\\\\Program Files\\\\IDEA"')
    assert load_servers_config(_write(tmp_path, windows)).servers["idea"].idea_dir == "C:\\Program Files\\IDEA"


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (_idea(roles=IDEA_SECOND_ROLE), r"servers\.idea\.roles"),
        (_idea().replace("roles.main", "roles.other"), r"servers\.idea\.roles"),
        (_idea(args='"--disable-script", "--read-only"'), r"servers\.idea\.args: .*--read-only"),
        (_idea(args='"--disable-script", "--read-only=true"'), r"servers\.idea\.args: .*--read-only"),
        (_idea(args='"--disable-script", "--default-project"'), r"servers\.idea\.args: .*--default-project"),
        (_idea(args='"--disable-script", "--default-project", "p"'), r"servers\.idea\.args: .*--default-project"),
        (_idea(args='"--disable-script", "--other"'), r"servers\.idea\.args: .*--other"),
        (_idea(args='"--disable-script", "--idea-dir"'), r"servers\.idea\.args: .*--idea-dir"),
        (_idea(args='"--disable-script", "--service-url"'), r"servers\.idea\.args: .*--service-url"),
        (_idea(args='"--disable-script", "--call-timeout-sec", "5"'), r"servers\.idea\.args: .*--call-timeout-sec"),
        (_idea(args='"--disable-script", "--audit-log"'), r"servers\.idea\.args: .*--audit-log"),
        (_idea(args='"--disable-script=false"'), r"servers\.idea\.args: .*--disable-script=false"),
        (_idea(args=""), "--disable-script"),
        (_idea(args='"--other"'), "--other"),
        (_idea(extra="audit_log = false"), r"servers\.idea: route"),
        (_idea(extra='route = "both"\naudit_log = false'), r"servers\.idea\.route"),
        (_idea(extra='route = "REST"\naudit_log = false'), r"servers\.idea\.route"),
        (_idea(extra='route = ""\naudit_log = false'), r"servers\.idea\.route"),
        (_idea(extra='route = "native"'), r"servers\.idea\.audit_log"),
        (_idea(extra='route = "native"\naudit_log = true'), r"servers\.idea\.audit_log"),
        (_idea(extra='route = "rest"\naudit_log = false'), r"servers\.idea: service_url"),
        (_idea(extra=f'{IDEA_NATIVE}\nidea_dir = "relative/idea"'), r"servers\.idea\.idea_dir"),
        (_idea(extra=f'{IDEA_NATIVE}\nproduct = "ETABS"'), r"servers\.idea\.product"),
        (_minimal(extra=f'service_url = "{IDEA_URL}"'), r"servers\.csi\.service_url"),
        (_minimal(extra='idea_dir = "/opt/idea"'), r"servers\.csi\.idea_dir"),
    ],
)
def test_idea_forbidden_options(tmp_path: Path, text: str, key: str) -> None:
    """Spec 0014 AC1: a second role, a forbidden or unknown argument, a missing requirement or route is refused."""
    with pytest.raises(ConfigError, match=key):
        load_servers_config(_write(tmp_path, text))


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:5000",
        "http://127.0.0.1",
        "http://127.0.0.2:8080",
        "http://localhost:5000",
        "HTTP://LOCALHOST:5000",
        "http://[::1]:5000",
        "https://127.0.0.1:5001",
    ],
)
def test_idea_service_url_loopback_accepted(tmp_path: Path, url: str) -> None:
    """Spec 0014 AC1: loopback hosts (IPv4, IPv6, `localhost`) are accepted for the REST service URL."""
    text = _idea(extra=f'route = "rest"\nservice_url = "{url}"\naudit_log = false')
    assert load_servers_config(_write(tmp_path, text)).servers["idea"].service_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:5000",
        "http://10.0.0.5:5000",
        "http://192.168.1.10:5000",
        "http://0.0.0.0:5000",
        "http://127.0.0.1.example.com:5000",
        "http://localhost.example.com:5000",
        "http://[::2]:5000",
        "http://user@127.0.0.1:5000",
        "http://127.0.0.1@example.com:5000",
        "ftp://127.0.0.1:5000",
        "127.0.0.1:5000",
        "http://",
        "http://127.0.0.1:99999",
        "http://[::1",
        "",
    ],
)
def test_idea_service_url_loopback_only(tmp_path: Path, url: str) -> None:
    """Spec 0014 AC1: a `service_url` whose host is not loopback (or that is not a plain http(s) URL) is refused."""
    good = _idea(extra=IDEA_REST)  # the section itself is valid: only the URL under test differs
    assert load_servers_config(_write(tmp_path, good)).servers["idea"].service_url == IDEA_URL
    for extra in (f'route = "rest"\nservice_url = "{url}"\naudit_log = false', f'{IDEA_NATIVE}\nservice_url = "{url}"'):
        with pytest.raises(ConfigError) as caught:
            load_servers_config(_write(tmp_path, _idea(extra=extra)))
        assert caught.value.key == "servers.idea.service_url"
    with pytest.raises(ConfigError, match=r"servers\.idea\.service_url"):
        load_servers_config(_write(tmp_path, _idea(extra=f"{IDEA_NATIVE}\nservice_url = 5000")))


@pytest.mark.parametrize(
    "name",
    [
        "SASAAH_IDEA_CALL_TIMEOUT_SEC",
        "SASAH_IDEA_READ_ONLY",
        "IDEA_DIR",
        "SASAAH_IDEA_SERVICE_URL",
        "sasaah_idea_default_project",
        "Sasah_Idea_X",
        "idea_dir",
    ],
)
def test_idea_env_keys_refused(tmp_path: Path, name: str) -> None:
    """Spec 0014 AC1: the three aliases of each server option are refused in `env`, in any letter case."""
    with pytest.raises(ConfigError, match=rf"servers\.idea\.env: .*{name.upper()}") as caught:
        load_servers_config(_write(tmp_path, _idea(extra=f'{IDEA_NATIVE}\nenv = {{ {name} = "1" }}')))
    assert caught.value.key == "servers.idea.env"
    # Other variables stay allowed, and the prefixes are the IDEA section's rule only.
    other = _idea(extra=f'{IDEA_NATIVE}\nenv = {{ IDEAL_X = "1", MY_IDEA_X = "2", IDEAS = "3" }}')
    assert set(load_servers_config(_write(tmp_path, other)).servers["idea"].env) == {"IDEAL_X", "MY_IDEA_X", "IDEAS"}
    csi = _minimal(extra=f'env = {{ {name} = "1" }}')
    assert name in load_servers_config(_write(tmp_path, csi)).servers["csi"].env


SAP2000_PROGRAM = '\n[host_programs.sap2000]\nexecutables = ["SAP2000.exe"]\n'

# ---- Plan 0020 T1: the idea-statica-mcp section (spec 0020 section 4.2, AC1) ----
_IDS_URL = "http://127.0.0.1:5000"
_IDS_COMMIT, _IDS_LOCK = "c" * 40, "d" * 64
_IDS_TOOLSETS = (
    '["core", "file", "read", "edit", "link", "analysis", "results", "define"]'  # all but view (section 4.4)
)
_IDS_TIMEOUTS = '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
_IDS_BUILD = f'build = {{ server_commit = "{_IDS_COMMIT}", uv_lock_sha256 = "{_IDS_LOCK}", version = "0.1.0" }}'
_IDS_ROLE = '[servers.idea.roles.main]\nclasses = ["session", "call", "long"]\ncall_timeout_s = 10\n'
_IDS_SECOND = _IDS_ROLE + '[servers.idea.roles.long]\nclasses = ["long"]\ncall_timeout_s = 20\n'
_IDS_NARROW = '[servers.idea.roles.main]\nclasses = ["session", "call"]\ncall_timeout_s = 10\n'


def _idea_statica(
    *,
    route: str | None = "legacy21",
    args: str = _IDS_TIMEOUTS,
    toolsets: str | None = _IDS_TOOLSETS,
    audit: str = "audit_log = false",
    build: str = _IDS_BUILD,
    extra: str = "",
    roles: str = _IDS_ROLE,
) -> str:
    """A `[servers.idea]` section of spec 0020 section 4.2 (plan 0020 T1); `extra` holds the section's own keys."""
    keys = [] if route is None else [f'route = "{route}"']
    if toolsets is not None:
        keys.append(f"toolsets = {toolsets}")
    body = "\n".join([*keys, audit, extra])
    return f"""
[servers.idea]
adapter = "idea-statica-mcp"
command = "/opt/idea-statica-mcp"
args = [{args}]
client_grace_s = 5
{build}
host_key = "idea"
{body}
{roles}
"""


def test_idea_statica_server_section(tmp_path: Path) -> None:
    """AC1: the idea-statica-mcp section with one role `main`, a route, the toolsets, the timeouts and the pin loads."""
    rest = _idea_statica(route="rest", extra=f'service_url = "{_IDS_URL}"\nhost_instance = "/opt/idea"')
    server = load_servers_config(_write(tmp_path, rest)).servers["idea"]
    assert (server.adapter, server.product, server.host_key) == ("idea-statica-mcp", "IDEA", "idea")
    assert (server.route, server.service_url, server.host_instance) == ("rest", _IDS_URL, "/opt/idea")
    assert server.toolsets == ("core", "file", "read", "edit", "link", "analysis", "results", "define")
    assert server.args == ("--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200")
    assert (server.build.server_commit, server.build.uv_lock_sha256, server.build.version) == (
        _IDS_COMMIT,
        _IDS_LOCK,
        "0.1.0",
    )
    # The shared machinery (build check, doctor) reads the normalized commit and version (spec 0020 section 4.3).
    assert (server.build.sasaah_commit, server.build.server_info_version) == (_IDS_COMMIT, "0.1.0")
    assert server.build.exe_sha256 is None
    assert server.audit_log is False
    assert tuple(server.roles) == ("main",)
    assert server.roles["main"].classes == ("session", "call", "long")
    assert server.roles["main"].call_timeout_s == 10
    legacy = load_servers_config(_write(tmp_path, _idea_statica(route="legacy21"))).servers["idea"]
    assert (legacy.route, legacy.service_url, legacy.host_instance) == ("legacy21", None, None)
    version = _idea_statica(extra='host_instance = "24.1"')
    assert load_servers_config(_write(tmp_path, version)).servers["idea"].host_instance == "24.1"
    windows = _idea_statica(extra='host_instance = "C:\\\\Program Files\\\\IDEA"')
    assert load_servers_config(_write(tmp_path, windows)).servers["idea"].host_instance == "C:\\Program Files\\IDEA"


@pytest.mark.parametrize(
    ("text", "key"),
    [
        (_idea_statica(roles=_IDS_SECOND), r"servers\.idea\.roles"),
        (_idea_statica(roles=_IDS_ROLE.replace("roles.main", "roles.other")), r"servers\.idea\.roles"),
        (_idea_statica(roles=_IDS_NARROW), r"servers\.idea\.roles"),
        (_idea_statica(args=f'{_IDS_TIMEOUTS}, "--read-only"'), r"servers\.idea\.args: .*--read-only"),
        (
            _idea_statica(args=f'{_IDS_TIMEOUTS}, "--include-unverified"'),
            r"servers\.idea\.args: .*--include-unverified",
        ),
        (_idea_statica(args=f'{_IDS_TIMEOUTS}, "--view-model"'), r"servers\.idea\.args: .*--view-model"),
        (_idea_statica(args=f'{_IDS_TIMEOUTS}, "--toolsets", "core"'), r"servers\.idea\.args: .*--toolsets"),
        (_idea_statica(args=f'{_IDS_TIMEOUTS}, "--host-mode", "rest"'), r"servers\.idea\.args: .*--host-mode"),
        (_idea_statica(args=f'{_IDS_TIMEOUTS}, "--workspace", "/tmp/x"'), r"servers\.idea\.args: .*--workspace"),
        (_idea_statica(args=f'{_IDS_TIMEOUTS}, "--disable-script"'), r"servers\.idea\.args: .*--disable-script"),
        (_idea_statica(args=f'{_IDS_TIMEOUTS}, "--audit-log"'), r"servers\.idea\.args: .*--audit-log"),
        (_idea_statica(args='"--timeout-fast", "10", "--timeout-normal", "60"'), r"servers\.idea: args must contain"),
        (_idea_statica(args=_IDS_TIMEOUTS.replace('"7200"', '"soon"')), r"servers\.idea\.args: .*--timeout-long"),
        (_idea_statica(route=None), r"servers\.idea: route is required"),
        (_idea_statica(route="auto"), r"servers\.idea\.route"),
        (_idea_statica(route="native"), r"servers\.idea\.route"),
        (_idea_statica(route="legacy21", extra=f'service_url = "{_IDS_URL}"'), r"servers\.idea\.service_url"),
        (_idea_statica(toolsets=None), r"servers\.idea: toolsets is required"),
        (_idea_statica(toolsets='["core", "view"]'), r"servers\.idea\.toolsets"),
        (_idea_statica(audit=""), r"servers\.idea\.audit_log"),
        (_idea_statica(audit="audit_log = true"), r"servers\.idea\.audit_log"),
        (
            _idea_statica(build=f'build = {{ sasaah_commit = "{_IDS_COMMIT}", exe_sha256 = "{_IDS_LOCK}" }}'),
            r"servers\.idea: build fields required for idea-statica-mcp: server_commit, uv_lock_sha256, version",
        ),
        (
            _idea_statica(build=f'build = {{ uv_lock_sha256 = "{_IDS_LOCK}", version = "0.1.0" }}'),
            r"build fields required for idea-statica-mcp: server_commit$",
        ),
        (
            _idea_statica(build=f'build = {{ server_commit = "{_IDS_COMMIT}", version = "0.1.0" }}'),
            r"build fields required for idea-statica-mcp: uv_lock_sha256$",
        ),
        (
            _idea_statica(build=f'build = {{ server_commit = "{_IDS_COMMIT}", uv_lock_sha256 = "{_IDS_LOCK}" }}'),
            r"build fields required for idea-statica-mcp: version$",
        ),
        (_idea_statica(extra='idea_dir = "/opt/idea"'), r"servers\.idea\.idea_dir"),
        (_idea_statica(extra='product = "ETABS"'), r"servers\.idea\.product"),
        (_idea_statica(extra='host_instance = "relative/idea"'), r"servers\.idea\.host_instance"),
    ],
)
def test_idea_statica_forbidden_options(tmp_path: Path, text: str, key: str) -> None:
    """AC1: a second role, `--read-only` and other flags, a missing or `auto` route, a missing pin field and any
    option the launcher builds are load errors naming the field."""
    with pytest.raises(ConfigError, match=key):
        load_servers_config(_write(tmp_path, text))


@pytest.mark.parametrize("url", ["http://10.0.0.5:5000", "http://example.com:5000", "https://u:p@127.0.0.1:5000"])
def test_idea_statica_service_url_loopback_only(tmp_path: Path, url: str) -> None:
    """AC1: the service URL of a rest section is loopback-only and credential-free; a legacy21 section refuses it."""
    for ok in (_IDS_URL, "http://localhost:5000", "http://[::1]:5000"):
        good = _idea_statica(route="rest", extra=f'service_url = "{ok}"')
        assert load_servers_config(_write(tmp_path, good)).servers["idea"].service_url == ok
    with pytest.raises(ConfigError) as caught:
        load_servers_config(_write(tmp_path, _idea_statica(route="rest", extra=f'service_url = "{url}"')))
    assert caught.value.key == "servers.idea.service_url"
    with pytest.raises(ConfigError) as refused:
        load_servers_config(_write(tmp_path, _idea_statica(route="legacy21", extra=f'service_url = "{_IDS_URL}"')))
    assert refused.value.key == "servers.idea.service_url"


@pytest.mark.parametrize("name", ["ENG_TIMEOUT_FAST", "IDEA_HOST_INSTANCE", "eng_workspace", "idea_service_url"])
def test_idea_statica_env_keys_refused(tmp_path: Path, name: str) -> None:
    """AC1: an `ENG_*` or `IDEA_*` key in `env` is refused (the launcher sets options by argument only)."""
    with pytest.raises(ConfigError, match=rf"servers\.idea\.env: .*{name.upper()}") as caught:
        load_servers_config(_write(tmp_path, _idea_statica(extra=f'env = {{ {name} = "1" }}')))
    assert caught.value.key == "servers.idea.env"
    other = _idea_statica(extra='env = { ENGINE = "1", MY_ENG_X = "2", IDEAS = "3" }')
    assert set(load_servers_config(_write(tmp_path, other)).servers["idea"].env) == {"ENGINE", "MY_ENG_X", "IDEAS"}


_ETABS_COMMIT = "e" * 40
_ETABS_LOCK = "f" * 64
_ETABS_VERSION = "0.1.0"


def _etabs_roles() -> str:
    return """
[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
"""


def _etabs(
    *,
    args: str = '"serve", "--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", '
    '"--timeout-long", "7200"',
    extra: str = "",
    roles: str | None = None,
    build: str | None = None,
) -> str:
    """A `[servers.etabs_mcp]` section of spec 0016 section 4.2 (plan 0016 T1)."""
    pin = build or (
        f'build = {{ server_commit = "{_ETABS_COMMIT}", '
        f'uv_lock_sha256 = "{_ETABS_LOCK}", version = "{_ETABS_VERSION}" }}'
    )
    return f"""
[servers.etabs_mcp]
adapter = "etabs-mcp"
command = "/opt/etabs-mcp/etabs-mcp"
args = [{args}]
client_grace_s = 5
{pin}
host_key = "etabs"
audit_log = false
{extra}
{roles if roles is not None else _etabs_roles()}
"""


def test_etabs_mcp_server_section(tmp_path: Path) -> None:
    """AC1: the etabs-mcp section holds the adapter, the build pin, the flags and one role (product ETABS)."""
    server = load_servers_config(_write(tmp_path, _etabs())).servers["etabs_mcp"]
    assert (server.adapter, server.product, server.host_key) == ("etabs-mcp", "ETABS", "etabs")
    assert server.command == "/opt/etabs-mcp/etabs-mcp"
    assert server.args == (
        "serve",
        "--toolsets",
        "core,read",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "7200",
    )
    assert (server.build.server_commit, server.build.uv_lock_sha256, server.build.version) == (
        _ETABS_COMMIT,
        _ETABS_LOCK,
        _ETABS_VERSION,
    )
    # The shared machinery (build check, doctor) reads the normalized commit and version.
    assert (server.build.sasaah_commit, server.build.server_info_version) == (_ETABS_COMMIT, _ETABS_VERSION)
    assert server.audit_log is False
    assert tuple(server.roles) == ("main",)
    assert server.roles["main"].classes == ("session", "call", "long")
    assert load_servers_config(_write(tmp_path, _etabs(extra='product = "ETABS"'))).servers["etabs_mcp"].product == (
        "ETABS"
    )
    # Attach is the server default: --host-instance without --host-mode attaches by pid.
    attached = load_servers_config(
        _write(
            tmp_path,
            _etabs(
                args='"serve", "--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", '
                '"--timeout-long", "7200", "--host-instance", "4242"'
            ),
        )
    ).servers["etabs_mcp"]
    assert attached.args[-1] == "4242"
    explicit = load_servers_config(
        _write(
            tmp_path,
            _etabs(
                args='"serve", "--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", '
                '"--timeout-long", "7200", "--host-mode", "attach", "--host-instance", "4242"'
            ),
        )
    ).servers["etabs_mcp"]
    assert explicit.args[-1] == "4242"


_ETABS_FORBIDDEN = [
    (_etabs(extra='toolsets = ["core", "plans"]'), "servers.etabs_mcp.toolsets", "plans"),
    (_etabs(args='"serve", "--toolsets", "core,read"'), "servers.etabs_mcp.args", "--timeout-fast"),
    (_etabs(args='"serve", "--toolsets", "core,read,plans"'), "servers.etabs_mcp.args", "plans"),
    (_etabs(args='"serve", "--toolsets=core,plans"'), "servers.etabs_mcp.args", "plans"),
    (_etabs(args='"serve", "--toolsets", "--host-mode", "launch"'), "servers.etabs_mcp.args", "--toolsets"),
    (_etabs(args='"serve", "--toolsets"'), "servers.etabs_mcp.args", "--toolsets"),
    (_etabs(args='"serve", "--host-mode", "launch"'), "servers.etabs_mcp.args", "--toolsets"),
    (
        _etabs().replace("audit_log = false", "audit_log = true"),
        "servers.etabs_mcp.audit_log",
        "audit_log",
    ),
    (
        _etabs(args='"serve", "--toolsets", "core,read", "--host-mode", "launch", "--host-instance", "4242"'),
        "servers.etabs_mcp.args",
        "--host-instance",
    ),
    (
        _etabs(args='"serve", "--toolsets", "core,read", "--host-mode=launch", "--host-instance=4242"'),
        "servers.etabs_mcp.args",
        "--host-instance",
    ),
    (
        _etabs(
            build=f'build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}", '
            f'server_commit = "{_ETABS_COMMIT}", uv_lock_sha256 = "{_ETABS_LOCK}", '
            f'version = "{_ETABS_VERSION}" }}'
        ),
        "servers.etabs_mcp",
        "sasaah_commit",
    ),
    (
        _etabs(
            build=f'build = {{ server_commit = "{_ETABS_COMMIT}", uv_lock_sha256 = "{_ETABS_LOCK}", '
            f'version = "{_ETABS_VERSION}", exe_sha256 = "{SHA}" }}'
        ),
        "servers.etabs_mcp",
        "exe_sha256",
    ),
    (
        _etabs(
            build=f'build = {{ server_commit = "{_ETABS_COMMIT}", uv_lock_sha256 = "{_ETABS_LOCK}", '
            f'version = "{_ETABS_VERSION}", server_info_version = "0.1.0" }}'
        ),
        "servers.etabs_mcp",
        "server_info_version",
    ),
    (
        _etabs(
            build=f'build = {{ server_commit = "{_ETABS_COMMIT}", uv_lock_sha256 = "{_ETABS_LOCK}", '
            f'version = "{_ETABS_VERSION}", addin_paths = ["/a.dll"], addin_sha256 = ["{SHA}"] }}'
        ),
        "servers.etabs_mcp",
        "add-in",
    ),
    (
        _etabs(build=f'build = {{ uv_lock_sha256 = "{_ETABS_LOCK}", version = "{_ETABS_VERSION}" }}'),
        "servers.etabs_mcp",
        "server_commit",
    ),
    (
        _etabs(build=f'build = {{ server_commit = "{_ETABS_COMMIT}", version = "{_ETABS_VERSION}" }}'),
        "servers.etabs_mcp",
        "uv_lock_sha256",
    ),
    (
        _etabs(build=f'build = {{ server_commit = "{_ETABS_COMMIT}", uv_lock_sha256 = "{_ETABS_LOCK}" }}'),
        "servers.etabs_mcp",
        "version",
    ),
    (
        _etabs(args='"serve", "--toolsets", "core,read", "--allow-replace-model"'),
        "servers.etabs_mcp.args",
        "--allow-replace-model",
    ),
    (_etabs(extra='product = "SAFE"'), "servers.etabs_mcp.product", "SAFE"),
    (
        _minimal().replace(
            f'exe_sha256 = "{SHA}"',
            f'exe_sha256 = "{SHA}", server_commit = "{_ETABS_COMMIT}"',
        ),
        "servers.csi",
        "server_commit",
    ),
    (
        _minimal().replace(
            f'exe_sha256 = "{SHA}"',
            f'exe_sha256 = "{SHA}", version = "{_ETABS_VERSION}"',
        ),
        "servers.csi",
        "version",
    ),
    (
        _minimal().replace(
            f'exe_sha256 = "{SHA}"',
            f'exe_sha256 = "{SHA}", uv_lock_sha256 = "{_ETABS_LOCK}"',
        ),
        "servers.csi",
        "uv_lock_sha256",
    ),
]


def test_etabs_mcp_forbidden_options(tmp_path: Path) -> None:
    """AC1: a plans toolset, a missing --toolsets flag, an audit log, a launch host-instance, a
    missing or foreign pin field, a replace-model flag, or etabs pin fields on a CSI section is a
    ConfigError naming the key."""
    for text, key, match in _ETABS_FORBIDDEN:
        with pytest.raises(ConfigError, match=match) as caught:
            load_servers_config(_write(tmp_path, text))
        assert caught.value.key == key


def test_etabs_mcp_single_topology(tmp_path: Path) -> None:
    """AC3: etabs-mcp binds one instance per process, so a second role is refused, as is a role
    that does not serve the session, call and long classes."""
    two = _etabs(
        roles="""
[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
[servers.etabs_mcp.roles.long]
classes = ["long"]
call_timeout_s = 20
"""
    )
    with pytest.raises(ConfigError, match="single") as caught:
        load_servers_config(_write(tmp_path, two))
    assert caught.value.key == "servers.etabs_mcp.roles"
    narrow = _etabs(
        roles="""
[servers.etabs_mcp.roles.main]
classes = ["session", "call"]
call_timeout_s = 10
"""
    )
    with pytest.raises(ConfigError, match="long") as caught:
        load_servers_config(_write(tmp_path, narrow))
    assert caught.value.key == "servers.etabs_mcp.roles"


def test_sap2000_server_section(tmp_path: Path) -> None:
    """AC1: `[servers.csi_sap2000]` runs the same executable with its own product, host key, roles and timeouts."""
    sap = _server("csi_sap2000", product="SAP2000", host_key="csi_sap2000").replace(
        "call_timeout_s = 10", "call_timeout_s = 88"
    )
    text = (
        _server("csi", product="ETABS", host_key="csi")
        + _server("csi_safe", product="SAFE", host_key="csi_safe")
        + sap
        + SAFE_PROGRAM
        + SAP2000_PROGRAM
    )
    config = load_servers_config(_write(tmp_path, text))
    assert set(config.servers) == {"csi", "csi_safe", "csi_sap2000"}
    etabs, safe_server, sap_server = (
        config.servers["csi"],
        config.servers["csi_safe"],
        config.servers["csi_sap2000"],
    )
    assert (etabs.product, safe_server.product, sap_server.product) == ("ETABS", "SAFE", "SAP2000")
    assert (etabs.host_key, safe_server.host_key, sap_server.host_key) == ("csi", "csi_safe", "csi_sap2000")
    assert etabs.command == safe_server.command == sap_server.command
    assert (etabs.roles["main"].call_timeout_s, sap_server.roles["main"].call_timeout_s) == (10, 88)
    assert config.host_program("SAP2000").executables == ("SAP2000.exe",)


_SAFE_COMMIT = "9" * 40
_SAFE_LOCK = "8" * 64
_SAFE_VERSION = "0.1.0"


def _safe_roles() -> str:
    return """
[servers.safe.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
"""


def _safe(
    *,
    args: str = (
        '"run", "--project", "/opt/safe-mcp", "--no-sync", "--locked", '
        '"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
        '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified"'
    ),
    extra: str = "",
    roles: str | None = None,
    build: str | None = None,
) -> str:
    """A `[servers.safe]` section of spec 0017 section 4.1 (plan 0017 T1)."""
    pin = build or (
        f'build = {{ server_commit = "{_SAFE_COMMIT}", uv_lock_sha256 = "{_SAFE_LOCK}", version = "{_SAFE_VERSION}" }}'
    )
    return f"""
[servers.safe]
adapter = "safe-mcp"
command = "/opt/uv"
args = [{args}]
client_grace_s = 5
{pin}
host_key = "safe"
audit_log = false
{extra}
{roles if roles is not None else _safe_roles()}
"""


def test_safe_mcp_server_section(tmp_path: Path) -> None:
    """AC1: the safe-mcp section holds the adapter, the build pin, the flags and one role (product SAFE)."""
    server = load_servers_config(_write(tmp_path, _safe() + SAFE_PROGRAM)).servers["safe"]
    assert (server.adapter, server.product, server.host_key) == ("safe-mcp", "SAFE", "safe")
    assert server.command == "/opt/uv"
    assert server.args[:4] == ("run", "--project", "/opt/safe-mcp", "--no-sync")
    assert (server.build.server_commit, server.build.uv_lock_sha256, server.build.version) == (
        _SAFE_COMMIT,
        _SAFE_LOCK,
        _SAFE_VERSION,
    )
    # The shared machinery (build check, doctor) reads the normalized commit and version.
    assert (server.build.sasaah_commit, server.build.server_info_version) == (_SAFE_COMMIT, _SAFE_VERSION)
    assert server.build.exe_sha256 is None  # a Python server pins no executable (spec 0017 section 4.1)
    assert server.audit_log is False
    assert tuple(server.roles) == ("main",)
    assert server.roles["main"].classes == ("session", "call", "long")
    assert server.roles["main"].call_timeout_s == 10
    assert server.client_grace_s == 5
    assert load_servers_config(_write(tmp_path, _safe(extra='product = "SAFE"'))).servers["safe"].product == "SAFE"
    assert load_servers_config(_write(tmp_path, _safe() + SAFE_PROGRAM)).host_program("SAFE").executables == (
        "SAFE.exe",
    )


_SAFE_FORBIDDEN = [
    (
        _safe(
            roles="""
[servers.safe.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
[servers.safe.roles.long]
classes = ["long"]
call_timeout_s = 20
"""
        ),
        "servers.safe.roles",
        "single",
    ),
    (
        _safe(
            roles="""
[servers.safe.roles.main]
classes = ["session", "call"]
call_timeout_s = 10
"""
        ),
        "servers.safe.roles",
        "long",
    ),
    (_safe(extra='toolsets = ["core", "plans"]'), "servers.safe.toolsets", "plans"),
    (_safe(extra='toolsets = ["evaluate"]'), "servers.safe.toolsets", "escape"),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,file", '
            '"--toolsets", "core,file,plans", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified"'
        ),
        "servers.safe.args",
        "repeat --toolsets",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--host-mode", "attach", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified"'
        ),
        "servers.safe.args",
        "repeat --host-mode",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-fast=99", "--timeout-normal", "60", "--timeout-long", "7200", '
            '"--include-unverified"'
        ),
        "servers.safe.args",
        "repeat --timeout-fast",
    ),
    (_safe(extra='toolsets = ["view"]'), "servers.safe.toolsets", "view"),
    (_safe(extra='toolsets = ["HOST_DESIGN"]'), "servers.safe.toolsets", "HOST_DESIGN"),
    (
        _safe(args='"safe-mcp", "--host-mode", "launch", "--timeout-fast", "10", "--timeout-normal", "60"'),
        "servers.safe.args",
        "--toolsets",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,plans", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "plans",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets=core,view", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "view",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,host_design", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "host_design",
    ),
    (
        _safe(
            args='"safe-mcp", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "--host-mode",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "attach", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "--host-mode",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode=fake", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "--host-mode",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "--timeout-fast",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "--timeout-normal",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60"'
        ),
        "servers.safe.args",
        "--timeout-long",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "--include-unverified",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", '
            '"--include-unverified", "--no-include-unverified"'
        ),
        "servers.safe.args",
        "--no-include-unverified",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", '
            '"--allow-replace-model"'
        ),
        "servers.safe.args",
        "--allow-replace-model",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", '
            '"--keep-host-on-exit"'
        ),
        "servers.safe.args",
        "--keep-host-on-exit",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--no-backup"'
        ),
        "servers.safe.args",
        "--no-backup",
    ),
    (
        _safe(
            args='"safe-mcp", "--host-mode", "launch", "--host-instance", "4242", '
            '"--toolsets", "core,read,file", '
            '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        ),
        "servers.safe.args",
        "--host-instance",
    ),
    (
        _safe().replace("audit_log = false", "audit_log = true"),
        "servers.safe.audit_log",
        "audit_log",
    ),
    (_safe(extra='product = "ETABS"'), "servers.safe.product", "ETABS"),
    (
        _safe(build=f'build = {{ uv_lock_sha256 = "{_SAFE_LOCK}", version = "{_SAFE_VERSION}" }}'),
        "servers.safe",
        "server_commit",
    ),
    (
        _safe(build=f'build = {{ server_commit = "{_SAFE_COMMIT}", version = "{_SAFE_VERSION}" }}'),
        "servers.safe",
        "uv_lock_sha256",
    ),
    (
        _safe(build=f'build = {{ server_commit = "{_SAFE_COMMIT}", uv_lock_sha256 = "{_SAFE_LOCK}" }}'),
        "servers.safe",
        "version",
    ),
    (
        _safe(
            build=f'build = {{ server_commit = "{_SAFE_COMMIT}", uv_lock_sha256 = "{_SAFE_LOCK}", '
            f'version = "{_SAFE_VERSION}", sasaah_commit = "{COMMIT}" }}'
        ),
        "servers.safe",
        "sasaah_commit",
    ),
    (
        _safe(
            build=f'build = {{ server_commit = "{_SAFE_COMMIT}", uv_lock_sha256 = "{_SAFE_LOCK}", '
            f'version = "{_SAFE_VERSION}", exe_sha256 = "{SHA}" }}'
        ),
        "servers.safe",
        "exe_sha256",
    ),
    (
        _safe(
            build=f'build = {{ server_commit = "{_SAFE_COMMIT}", uv_lock_sha256 = "{_SAFE_LOCK}", '
            f'version = "{_SAFE_VERSION}", server_info_version = "0.1.0" }}'
        ),
        "servers.safe",
        "server_info_version",
    ),
    (
        _safe(
            build=f'build = {{ server_commit = "{_SAFE_COMMIT}", uv_lock_sha256 = "{_SAFE_LOCK}", '
            f'version = "{_SAFE_VERSION}", addin_paths = ["/a.dll"], addin_sha256 = ["{SHA}"] }}'
        ),
        "servers.safe",
        "add-in",
    ),
    (
        _minimal().replace(
            f'exe_sha256 = "{SHA}"',
            f'exe_sha256 = "{SHA}", server_commit = "{_SAFE_COMMIT}"',
        ),
        "servers.csi",
        "server_commit",
    ),
    (
        _minimal().replace(
            f'exe_sha256 = "{SHA}"',
            f'exe_sha256 = "{SHA}", uv_lock_sha256 = "{_SAFE_LOCK}"',
        ),
        "servers.csi",
        "uv_lock_sha256",
    ),
    (
        _minimal().replace(
            f'exe_sha256 = "{SHA}"',
            f'exe_sha256 = "{SHA}", version = "{_SAFE_VERSION}"',
        ),
        "servers.csi",
        "version",
    ),
    (
        _safe(extra='env = { ENG_TOOLSETS = "core" }'),
        "servers.safe.env",
        "ENG_TOOLSETS",
    ),
    (
        _safe(extra='env = { eng_allow_replace_model = "1" }'),
        "servers.safe.env",
        "ENG_ALLOW_REPLACE_MODEL",
    ),
    (
        _safe(extra='env = { SAFE_MCP_FAKE_HOST = "1" }'),
        "servers.safe.env",
        "SAFE_MCP_FAKE_HOST",
    ),
]


def test_safe_mcp_section_rules(tmp_path: Path) -> None:
    """AC1: a second role, a wrong class set, a refused toolset, a missing or refused flag, an audit log,
    a wrong product, a missing or foreign pin field, a standalone pin field on a CSI section, or an
    option-alias env name is a ConfigError naming the key."""
    for text, key, match in _SAFE_FORBIDDEN:
        with pytest.raises(ConfigError, match=match) as caught:
            load_servers_config(_write(tmp_path, text))
        assert caught.value.key == key


_SAP2000_COMMIT = "0" * 40
_SAP2000_LOCK = "1" * 64
_SAP2000_VERSION = "0.1.0"

_SAP2000_TOOLSETS = "core,read,file,define,edit,loads,analysis,results,host_design,tables"


def _sap2000_roles() -> str:
    return """
[servers.sap2000.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
"""


def _sap2000(
    *,
    args: str | None = None,
    extra: str = "",
    roles: str | None = None,
    build: str | None = None,
) -> str:
    """A `[servers.sap2000]` section of spec 0018 section 4.1 (plan 0018 T1)."""
    flags = args or (
        '"sap2000-mcp", "--host-mode", "launch", "--toolsets", "'
        + _SAP2000_TOOLSETS
        + '", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified"'
    )
    pin = build or (
        f'build = {{ server_commit = "{_SAP2000_COMMIT}", '
        f'uv_lock_sha256 = "{_SAP2000_LOCK}", version = "{_SAP2000_VERSION}" }}'
    )
    return f"""
[servers.sap2000]
adapter = "sap2000-mcp"
command = "/opt/uv"
args = [{flags}]
client_grace_s = 5
{pin}
host_key = "sap2000"
audit_log = false
{extra}
{roles if roles is not None else _sap2000_roles()}
"""


def test_sap2000_mcp_server_section(tmp_path: Path) -> None:
    """AC1: the sap2000-mcp section holds the adapter, the shared build pin, the flags and one role
    (product SAP2000, resolved from `.SDB` by the adapter)."""
    server = load_servers_config(_write(tmp_path, _sap2000() + SAP2000_PROGRAM)).servers["sap2000"]
    assert (server.adapter, server.product, server.host_key) == ("sap2000-mcp", "SAP2000", "sap2000")
    assert server.command == "/opt/uv"
    assert server.args[:4] == ("sap2000-mcp", "--host-mode", "launch", "--toolsets")
    assert "--include-unverified" in server.args
    assert (server.build.server_commit, server.build.uv_lock_sha256, server.build.version) == (
        _SAP2000_COMMIT,
        _SAP2000_LOCK,
        _SAP2000_VERSION,
    )
    # The shared machinery (build check, doctor) reads the normalized commit and version.
    assert (server.build.sasaah_commit, server.build.server_info_version) == (_SAP2000_COMMIT, _SAP2000_VERSION)
    assert server.build.exe_sha256 is None  # a Python server pins no executable (spec 0018 section 4.1)
    assert server.audit_log is False
    assert tuple(server.roles) == ("main",)
    assert server.roles["main"].classes == ("session", "call", "long")
    assert server.roles["main"].call_timeout_s == 10
    assert server.client_grace_s == 5
    assert (
        load_servers_config(_write(tmp_path, _sap2000(extra='product = "SAP2000"'))).servers["sap2000"].product
        == "SAP2000"
    )
    assert load_servers_config(_write(tmp_path, _sap2000() + SAP2000_PROGRAM)).host_program("SAP2000").executables == (
        "SAP2000.exe",
    )
    # The design toolset is served (spec 0018 section 4.3): host_design is allowed on the section and in args.
    assert (
        "host_design"
        in load_servers_config(_write(tmp_path, _sap2000(extra='toolsets = ["host_design"]')))
        .servers["sap2000"]
        .toolsets
    )
    assert "host_design" in ",".join(load_servers_config(_write(tmp_path, _sap2000())).servers["sap2000"].args)


def test_sap2000_mcp_single_topology_required(tmp_path: Path) -> None:
    """AC5: sap2000-mcp binds one instance per process, so a second role is refused, as is a role
    that does not serve the session, call and long classes."""
    two = _sap2000(
        roles="""
[servers.sap2000.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
[servers.sap2000.roles.long]
classes = ["long"]
call_timeout_s = 20
"""
    )
    with pytest.raises(ConfigError, match="single") as caught:
        load_servers_config(_write(tmp_path, two))
    assert caught.value.key == "servers.sap2000.roles"
    narrow = _sap2000(
        roles="""
[servers.sap2000.roles.main]
classes = ["session", "call"]
call_timeout_s = 10
"""
    )
    with pytest.raises(ConfigError, match="long") as caught:
        load_servers_config(_write(tmp_path, narrow))
    assert caught.value.key == "servers.sap2000.roles"


def test_sap2000_mcp_classical_ini_preset_forbidden(tmp_path: Path) -> None:
    """Lane 9b: `--allow-classical-ini-preset` rewrites the owner's SAP2000 ini at launch; a section
    carrying it is refused like the other attach-mode flags of spec 0018 section 4.1 rule 3."""
    preset = _sap2000(
        args=(
            '"sap2000-mcp", "--host-mode", "launch", "--toolsets", "'
            + _SAP2000_TOOLSETS
            + '", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", '
            + '"--allow-classical-ini-preset"'
        )
    )
    with pytest.raises(ConfigError, match="allow-classical-ini-preset") as caught:
        load_servers_config(_write(tmp_path, preset))
    assert caught.value.key == "servers.sap2000.args"


def test_sap2000_mcp_include_unverified_required(tmp_path: Path) -> None:
    """Lane 9b: without `--include-unverified` the real server lists only verified tools, and no
    sap2000-mcp tool is verified at the pinned commit (observed: `--list-tools` without the flag
    returns 0 tools), so a section without it is refused at load instead of failing every run at
    the build check; the negated spelling is refused too."""
    missing = _sap2000(
        args=(
            '"sap2000-mcp", "--host-mode", "launch", "--toolsets", "'
            + _SAP2000_TOOLSETS
            + '", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
        )
    )
    with pytest.raises(ConfigError, match="include-unverified") as caught:
        load_servers_config(_write(tmp_path, missing))
    assert caught.value.key == "servers.sap2000.args"
    negated = _sap2000(
        args=(
            '"sap2000-mcp", "--host-mode", "launch", "--toolsets", "'
            + _SAP2000_TOOLSETS
            + '", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", '
            + '"--include-unverified", "--no-include-unverified"'
        )
    )
    with pytest.raises(ConfigError, match="no-include-unverified") as caught:
        load_servers_config(_write(tmp_path, negated))
    assert caught.value.key == "servers.sap2000.args"


def test_standalone_repeated_flags_refused(tmp_path: Path) -> None:
    """Lane 13: the repeated-flag refusal covers every standalone section, not only sap2000-mcp:
    the validator reads the first occurrence while the server's argparse takes the last, so a
    repeated `--host-mode` or `--toolsets` on etabs-mcp or safe-mcp is refused in either spelling,
    as are repeated server timeouts on revit-mcp and idea-statica-mcp and a repeated `--toolsets`
    on generic-mcp; a single occurrence still loads, and revit-mcp `--allow-dir` repeats load
    (that server appends each occurrence)."""
    etabs_base = (
        '"serve", "--toolsets", "core,read", "--host-mode", "launch", '
        '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
    )
    for repeated in (
        ', "--host-mode", "attach"',
        ', "--host-mode=attach"',
        ', "--toolsets", "core,plans"',
        ', "--toolsets=core,plans"',
        ', "--timeout-long", "90"',
    ):
        with pytest.raises(ConfigError, match="must not repeat") as caught:
            load_servers_config(_write(tmp_path, _etabs(args=etabs_base + repeated)))
        assert caught.value.key == "servers.etabs_mcp.args"
    assert load_servers_config(_write(tmp_path, _etabs(args=etabs_base))).servers["etabs_mcp"].args[-1] == "7200"

    safe_base = (
        '"safe-mcp", "--host-mode", "launch", "--toolsets", "core,read,file", "--include-unverified", '
        '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"'
    )
    for repeated in (
        ', "--host-mode", "attach"',
        ', "--host-mode=attach"',
        ', "--toolsets", "core,plans"',
        ', "--timeout-fast=10"',
    ):
        with pytest.raises(ConfigError, match="must not repeat") as caught:
            load_servers_config(_write(tmp_path, _safe(args=safe_base + repeated)))
        assert caught.value.key == "servers.safe.args"
    assert load_servers_config(_write(tmp_path, _safe(args=safe_base))).servers["safe"].args[-1] == "7200"

    with pytest.raises(ConfigError, match="must not repeat") as caught:
        load_servers_config(_write(tmp_path, _revit_mcp(args=_REVIT_MCP_ARGS + ', "--timeout-fast", "10"')))
    assert caught.value.key == "servers.revit.args"
    revit_dirs = _revit_mcp(args=_REVIT_MCP_ARGS + ', "--allow-dir", "/opt/a", "--allow-dir", "/opt/b"')
    assert load_servers_config(_write(tmp_path, revit_dirs)).servers["revit"].args[-1] == "/opt/b"

    with pytest.raises(ConfigError, match="must not repeat") as caught:
        load_servers_config(_write(tmp_path, _idea_statica(args=_IDS_TIMEOUTS + ', "--timeout-normal=60"')))
    assert caught.value.key == "servers.idea.args"

    with pytest.raises(ConfigError, match="must not repeat") as caught:
        load_servers_config(
            _write(tmp_path, _generic(args='"serve", "--toolsets", "core,read", "--toolsets", "core,plans"'))
        )
    assert caught.value.key == "servers.dxf_mcp.args"


def test_sap2000_mcp_repeated_flags_refused(tmp_path: Path) -> None:
    """Lane 9b: the section validator reads the first `--toolsets`/`--host-mode`/`--timeout-*` while
    the server's argparse takes the last, so a repeated flag is refused (also in `--flag=value` form)."""
    base = (
        '"sap2000-mcp", "--host-mode", "launch", "--toolsets", "'
        + _SAP2000_TOOLSETS
        + '", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified"'
    )
    for repeated in (
        ', "--toolsets", "plans"',
        ', "--toolsets=plans"',
        ', "--host-mode", "attach"',
        ', "--timeout-fast", "10"',
        ', "--timeout-normal=60"',
        ', "--timeout-long", "7200"',
    ):
        with pytest.raises(ConfigError, match="must not repeat") as caught:
            load_servers_config(_write(tmp_path, _sap2000(args=base + repeated)))
        assert caught.value.key == "servers.sap2000.args"


_GENERIC_COMMIT = "d" * 40
_GENERIC_LOCK = "e" * 64
_GENERIC_VERSION = "0.2.0"


def _generic_roles() -> str:
    return """
[servers.dxf_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
"""


def _generic(
    *,
    args: str = '"serve", "--toolsets", "core,read", "--dwg-backend", "auto"',
    extra: str = "",
    roles: str | None = None,
    build: str | None = None,
    profile: str | None = "dxf_mcp",
) -> str:
    """A `[servers.dxf_mcp]` section of spec 0022 section 4.3 (plan 0022 T1)."""
    pin = build or (
        f'build = {{ server_commit = "{_GENERIC_COMMIT}", '
        f'uv_lock_sha256 = "{_GENERIC_LOCK}", version = "{_GENERIC_VERSION}" }}'
    )
    profile_line = f'profile = "{profile}"' if profile is not None else ""
    return f"""
[servers.dxf_mcp]
adapter = "generic-mcp"
{profile_line}
command = "/opt/dxf-mcp/dxf-mcp"
args = [{args}]
client_grace_s = 5
{pin}
host_key = "dxf"
{extra}
{roles if roles is not None else _generic_roles()}
"""


def test_generic_mcp_server_section(tmp_path: Path) -> None:
    """AC1: the generic-mcp section holds the adapter, the profile, the owner pin variant and one role."""
    server = load_servers_config(_write(tmp_path, _generic())).servers["dxf_mcp"]
    assert (server.adapter, server.profile, server.host_key) == ("generic-mcp", "dxf_mcp", "dxf")
    assert server.product == ""  # the profile names the server; a generic section names no product
    assert server.command == "/opt/dxf-mcp/dxf-mcp"
    assert (server.build.server_commit, server.build.uv_lock_sha256, server.build.version) == (
        _GENERIC_COMMIT,
        _GENERIC_LOCK,
        _GENERIC_VERSION,
    )
    # The shared machinery (build check, doctor) reads the normalized commit and version.
    assert (server.build.sasaah_commit, server.build.server_info_version) == (_GENERIC_COMMIT, _GENERIC_VERSION)
    assert server.build.exe_sha256 is None  # a Python server pins no executable (spec 0022 section 4.3)
    assert tuple(server.roles) == ("main",)
    assert server.roles["main"].classes == ("session", "call", "long")
    # The third-party pin variant carries the reported version only, with no owner commit.
    third_party = load_servers_config(
        _write(tmp_path, _generic(build=f'build = {{ version = "{_GENERIC_VERSION}" }}'))
    ).servers["dxf_mcp"]
    assert (third_party.build.version, third_party.build.server_commit, third_party.build.sasaah_commit) == (
        _GENERIC_VERSION,
        None,
        None,
    )
    assert third_party.build.server_info_version == _GENERIC_VERSION
    refused = [
        (_generic(profile=None), "servers.dxf_mcp.profile"),
        (_generic(profile=""), "servers.dxf_mcp.profile"),
        (_generic(profile="DxF-Mcp"), "servers.dxf_mcp.profile"),
        (_generic(extra='product = "DXF"'), "servers.dxf_mcp.product"),
        (
            _generic(
                roles="""
[servers.dxf_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
[servers.dxf_mcp.roles.long]
classes = ["long"]
call_timeout_s = 20
"""
            ),
            "servers.dxf_mcp.roles",
        ),
        (
            _generic(
                roles="""
[servers.dxf_mcp.roles.main]
classes = ["session", "call"]
call_timeout_s = 10
"""
            ),
            "servers.dxf_mcp.roles",
        ),
        (_generic(extra='toolsets = ["core", "plans"]'), "servers.dxf_mcp.toolsets"),
        (
            _generic(args='"serve", "--toolsets", "core,plans", "--dwg-backend", "auto"'),
            "servers.dxf_mcp.args",
        ),
        # B-990: the launcher owns the dxf-mcp `--allow-dir` confinement; the section may not carry
        # it in args (either spelling) nor as DXF_ALLOWED_DIRS in env.
        (
            _generic(args='"serve", "--allow-dir", "/opt/elsewhere"'),
            "servers.dxf_mcp.args",
        ),
        (
            _generic(args='"serve", "--allow-dir=/opt/elsewhere"'),
            "servers.dxf_mcp.args",
        ),
        (
            _generic(extra='env = { DXF_ALLOWED_DIRS = "/opt/elsewhere" }'),
            "servers.dxf_mcp.env",
        ),
        (
            _generic(build=f'build = {{ server_commit = "{_GENERIC_COMMIT}", version = "{_GENERIC_VERSION}" }}'),
            "servers.dxf_mcp",
        ),
        (
            _generic(build=f'build = {{ version = "{_GENERIC_VERSION}", sasaah_commit = "{COMMIT}" }}'),
            "servers.dxf_mcp",
        ),
        (
            _generic(
                build=f'build = {{ server_commit = "{_GENERIC_COMMIT}", uv_lock_sha256 = "{_GENERIC_LOCK}", '
                f'version = "{_GENERIC_VERSION}", exe_sha256 = "{SHA}" }}'
            ),
            "servers.dxf_mcp",
        ),
        (_generic(build="build = {}"), "servers.dxf_mcp"),
    ]
    for text, key in refused:
        with pytest.raises(ConfigError) as caught:
            load_servers_config(_write(tmp_path, text))
        assert caught.value.key == key, text
    # `profile` is refused on the other adapters.
    with pytest.raises(ConfigError) as caught:
        load_servers_config(_write(tmp_path, _minimal(extra='profile = "dxf_mcp"')))
    assert caught.value.key == "servers.csi.profile"


def test_generic_mcp_profile_messages(tmp_path: Path) -> None:
    """The profile refusals name the rule: a missing stem, and an ill-formed one."""
    with pytest.raises(ConfigError, match="required") as caught:
        load_servers_config(_write(tmp_path, _generic(profile=None)))
    assert caught.value.key == "servers.dxf_mcp.profile"
    with pytest.raises(ConfigError, match="file stem") as caught:
        load_servers_config(_write(tmp_path, _generic(profile="DxF-Mcp")))
    assert caught.value.key == "servers.dxf_mcp.profile"


def test_generic_mcp_without_toolsets_flag(tmp_path: Path) -> None:
    """A generic section need not carry --toolsets; only a plans entry is refused."""
    server = load_servers_config(_write(tmp_path, _generic(args='"serve", "--dwg-backend", "auto"'))).servers["dxf_mcp"]
    assert server.adapter == "generic-mcp"


_REVIT_MCP_COMMIT = "7" * 40
_REVIT_MCP_LOCK = "6" * 64
_REVIT_MCP_VERSION = "0.1.0"
_REVIT_MCP_ARGS = (
    '"run", "--project", "/opt/revit-mcp", "revit-mcp", "serve", '
    '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "600"'
)
_REVIT_MCP_ROLE = """
[servers.revit.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 1200
"""


def _revit_mcp(
    *,
    args: str = _REVIT_MCP_ARGS,
    toolsets: str = '["core", "read", "structure_read"]',
    extra: str = "",
    roles: str = _REVIT_MCP_ROLE,
    build: str | None = None,
) -> str:
    """A `[servers.revit]` section of spec 0019 section 4.2 (plan 0019 T1)."""
    pin = build or (
        f'build = {{ server_commit = "{_REVIT_MCP_COMMIT}", '
        f'uv_lock_sha256 = "{_REVIT_MCP_LOCK}", version = "{_REVIT_MCP_VERSION}" }}'
    )
    return f"""
[servers.revit]
adapter = "revit-mcp"
command = "/usr/bin/uv"
args = [{args}]
checkout = "/opt/revit-mcp"
toolsets = {toolsets}
client_grace_s = 5
{pin}
host_key = "revit"
audit_log = false
{extra}
{roles}
"""


def test_revit_mcp_server_section(tmp_path: Path) -> None:
    """AC1: the revit-mcp section holds the adapter, the checkout, the build pin, the timeout flags and one role."""
    server = load_servers_config(_write(tmp_path, _revit_mcp())).servers["revit"]
    assert (server.adapter, server.product, server.host_key) == ("revit-mcp", "Revit", "revit")
    assert (server.command, server.checkout) == ("/usr/bin/uv", "/opt/revit-mcp")
    assert server.args[-6:] == ("--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "600")
    assert server.toolsets == ("core", "read", "structure_read")
    assert (server.build.server_commit, server.build.uv_lock_sha256, server.build.version) == (
        _REVIT_MCP_COMMIT,
        _REVIT_MCP_LOCK,
        _REVIT_MCP_VERSION,
    )
    # The shared machinery (build check, doctor) reads the normalized commit and version; a Python server pins no exe.
    assert (server.build.sasaah_commit, server.build.server_info_version) == (_REVIT_MCP_COMMIT, _REVIT_MCP_VERSION)
    assert server.build.exe_sha256 is None
    assert server.audit_log is False
    assert tuple(server.roles) == ("main",)
    assert server.roles["main"].classes == ("session", "call", "long")
    assert server.roles["main"].call_timeout_s == 1200


def test_revit_mcp_parameters_role_map(tmp_path: Path) -> None:
    """Plan 0019 T5: `[servers.revit.parameters.<family>]` is allowed for revit-mcp, with the 0011 load rules."""
    extra = """
[servers.revit.parameters."Concrete-Rectangular-Column".section_b]
name = "b"
builtin = "STRUCTURAL_SECTION_COMMON_WIDTH"
status = "reference"
"""
    server = load_servers_config(_write(tmp_path, _revit_mcp(extra=extra))).servers["revit"]
    assert server.parameters["Concrete-Rectangular-Column"]["section_b"]["name"] == "b"
    bad = _revit_mcp(
        extra=extra.replace('status = "reference"', 'status = "approved"'),
    )
    with pytest.raises(ConfigError, match=r"servers\.revit\.parameters"):
        load_servers_config(_write(tmp_path, bad))


def test_revit_mcp_single_topology(tmp_path: Path) -> None:
    """AC1: the server binds one Revit instance per process, so a second role is refused, as is a main role
    that does not serve the session, call and long classes."""
    two = _revit_mcp(
        roles=_REVIT_MCP_ROLE + '\n[servers.revit.roles.long]\nclasses = ["long"]\ncall_timeout_s = 2000\n',
    )
    with pytest.raises(ConfigError, match="single") as caught:
        load_servers_config(_write(tmp_path, two))
    assert caught.value.key == "servers.revit.roles"
    narrow = _revit_mcp(roles='\n[servers.revit.roles.main]\nclasses = ["session", "call"]\ncall_timeout_s = 1200\n')
    with pytest.raises(ConfigError, match="long") as caught:
        load_servers_config(_write(tmp_path, narrow))
    assert caught.value.key == "servers.revit.roles"


_REVIT_MCP_FORBIDDEN = [
    (_revit_mcp(args=_REVIT_MCP_ARGS + ', "--call-timeout-sec", "5"'), "servers.revit.args", "--call-timeout-sec"),
    (_revit_mcp(args=_REVIT_MCP_ARGS + ', "--audit-log", "/tmp/a.jsonl"'), "servers.revit.args", "--audit-log"),
    (_revit_mcp().replace("audit_log = false", "audit_log = true"), "servers.revit.audit_log", "audit_log"),
    (_revit_mcp(args=_REVIT_MCP_ARGS + ', "--include-unverified"'), "servers.revit.args", "--include-unverified"),
    (_revit_mcp(args=_REVIT_MCP_ARGS + ', "--host-mode", "fake"'), "servers.revit.args", "--host-mode"),
    (_revit_mcp(args=_REVIT_MCP_ARGS + ', "--toolsets", "core"'), "servers.revit.args", "--toolsets"),
    (_revit_mcp(args=_REVIT_MCP_ARGS + ', "--host-instance", "4242"'), "servers.revit.args", "--host-instance"),
    (
        _revit_mcp(args=_REVIT_MCP_ARGS.replace(', "--timeout-long", "600"', "")),
        "servers.revit.args",
        "--timeout-long",
    ),
    (_revit_mcp(toolsets='["core", "plans"]'), "servers.revit.toolsets", "plans"),
    (_revit_mcp(extra='env = { ENG_STATE_DIR = "/tmp/x" }'), "servers.revit.env", "ENG_"),
    (_revit_mcp(extra='env = { REVIT_MCP_FAKE_HOST = "1" }'), "servers.revit.env", "REVIT_MCP_"),
    (_revit_mcp().replace('checkout = "/opt/revit-mcp"\n', ""), "servers.revit.checkout", "checkout"),
    (_revit_mcp().replace('"/opt/revit-mcp"', '"opt/revit-mcp"'), "servers.revit.checkout", "absolute"),
    (_revit_mcp(extra='product = "ETABS"'), "servers.revit.product", "Revit"),
    (
        _revit_mcp(build=f'build = {{ uv_lock_sha256 = "{_REVIT_MCP_LOCK}", version = "{_REVIT_MCP_VERSION}" }}'),
        "servers.revit",
        "server_commit",
    ),
    (
        _revit_mcp(build=f'build = {{ server_commit = "{_REVIT_MCP_COMMIT}", version = "{_REVIT_MCP_VERSION}" }}'),
        "servers.revit",
        "uv_lock_sha256",
    ),
    (
        _revit_mcp(
            build=f'build = {{ server_commit = "{_REVIT_MCP_COMMIT}", uv_lock_sha256 = "{_REVIT_MCP_LOCK}", '
            f'version = "{_REVIT_MCP_VERSION}", exe_sha256 = "{SHA}" }}'
        ),
        "servers.revit",
        "exe_sha256",
    ),
    (
        _revit_mcp(
            build=f'build = {{ sasaah_commit = "{COMMIT}", server_commit = "{_REVIT_MCP_COMMIT}", '
            f'uv_lock_sha256 = "{_REVIT_MCP_LOCK}", version = "{_REVIT_MCP_VERSION}" }}'
        ),
        "servers.revit",
        "sasaah_commit",
    ),
]


def test_revit_mcp_forbidden_options(tmp_path: Path) -> None:
    """AC1: an audit log, a call-timeout flag, an unverified tool, a host mode or instance in args, a missing
    timeout flag, a plans toolset, an ENG_ or REVIT_MCP_ variable, a missing or foreign build field, and a
    missing or relative checkout are ConfigErrors naming the key."""
    for text, key, match in _REVIT_MCP_FORBIDDEN:
        with pytest.raises(ConfigError, match=match) as caught:
            load_servers_config(_write(tmp_path, text))
        assert caught.value.key == key, text


def test_revit_mcp_toolsets_and_instance(tmp_path: Path) -> None:
    """B-761: empty toolsets refused; a pid host_instance accepted, a non-pid refused; workspace is revit-mcp only."""
    for text in (
        _revit_mcp(toolsets="[]"),
        _revit_mcp().replace('toolsets = ["core", "read", "structure_read"]\n', ""),
    ):
        with pytest.raises(ConfigError, match="toolsets") as caught:
            load_servers_config(_write(tmp_path, text))
        assert caught.value.key == "servers.revit.toolsets", text
    server = load_servers_config(
        _write(tmp_path, _revit_mcp(extra='host_instance = "4242"\nworkspace = "/opt/ws"'))
    ).servers["revit"]
    assert server.host_instance == "4242"
    assert server.workspace == "/opt/ws"
    for extra in ('host_instance = "abc"', 'host_instance = "0"', 'host_instance = "-1"', 'workspace = "relative/ws"'):
        with pytest.raises(ConfigError) as caught:
            load_servers_config(_write(tmp_path, _revit_mcp(extra=extra)))
        assert caught.value.key in ("servers.revit.host_instance", "servers.revit.workspace"), extra
    with pytest.raises(ConfigError) as caught:
        load_servers_config(_write(tmp_path, _minimal(extra='workspace = "/opt/ws"')))
    assert caught.value.key == "servers.csi.workspace"


def test_model_servers_table(tmp_path: Path) -> None:
    """Lane 18: `[model_servers]` names model keys to server sections; an unknown section names the key."""
    text = _minimal() + '\n[model_servers]\ntower = "csi"\n'
    config = load_servers_config(_write(tmp_path, text))
    assert dict(config.model_servers) == {"tower": "csi"}
    assert load_servers_config(_write(tmp_path, _minimal())).model_servers == {}
    with pytest.raises(ConfigError, match="nope") as caught:
        load_servers_config(_write(tmp_path, _minimal() + '\n[model_servers]\ntower = "nope"\n'))
    assert caught.value.key == "model_servers.tower"
    assert "nope" in str(caught.value)


def test_two_sections_of_one_adapter_refused(tmp_path: Path) -> None:
    """Lane 18: with several sections, two of one adapter (and product) are refused naming the later section."""
    text = _server("first", product="ETABS", host_key="first") + _server("second", product="ETABS", host_key="second")
    with pytest.raises(ConfigError, match="two sections of one adapter in one run are not specified") as caught:
        load_servers_config(_write(tmp_path, text))
    assert caught.value.key == "servers.second.adapter"
    assert "two sections of one adapter in one run are not specified" in str(caught.value)
    # The CSI adapter's sections for different products stay distinct (spec 0008 AC1, as before).
    mixed = (
        _server("csi", product="ETABS", host_key="csi")
        + _server("csi_safe", product="SAFE", host_key="csi_safe")
        + SAFE_PROGRAM
    )
    assert set(load_servers_config(_write(tmp_path, mixed)).servers) == {"csi", "csi_safe"}
