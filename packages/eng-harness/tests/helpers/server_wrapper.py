"""A stand-in server executable that starts a fake script with the arguments it receives (test code).

On POSIX a shell wrapper; on Windows a tiny compiled program, because a script cannot be created directly
there. The `env` pairs are set for the script either way (the IDEA sections may not carry them in `env`).
"""

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

_WRAPPER_CS = """
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;

class Wrapper
{
    static string Quote(string s)
    {
        if (s.Length > 0 && s.IndexOfAny(new char[] { ' ', '\\t', '"' }) < 0) return s;
        var sb = new StringBuilder();
        sb.Append('"');
        int bs = 0;
        foreach (char c in s)
        {
            if (c == '\\\\') { bs++; continue; }
            if (c == '"') { sb.Append('\\\\', bs * 2 + 1); sb.Append('"'); bs = 0; continue; }
            sb.Append('\\\\', bs); bs = 0; sb.Append(c);
        }
        sb.Append('\\\\', bs * 2);
        sb.Append('"');
        return sb.ToString();
    }

    static int Main(string[] args)
    {
        var parts = new List<string>();
        parts.Add(Quote(__SCRIPT__));
        foreach (var a in args) parts.Add(Quote(a));
        var psi = new ProcessStartInfo();
        psi.FileName = __PYTHON__;
        __ENV__
        psi.Arguments = string.Join(" ", parts.ToArray());
        psi.UseShellExecute = false;
        var p = Process.Start(psi);
        p.WaitForExit();
        return p.ExitCode;
    }
}
"""


def server_wrapper(tmp_path: Path, name: str, script: Path, env: Mapping[str, str]) -> Path:
    """The wrapper program `name` in `tmp_path`, starting `script` (a Python file) with its own arguments."""
    if os.name != "nt":
        wrapper = tmp_path / name
        exports = "".join(f'export {key}="{value}"\n' for key, value in env.items())
        wrapper.write_text(f'#!/bin/sh\n{exports}exec "{sys.executable}" "{script}" "$@"\n')
        wrapper.chmod(0o755)
        return wrapper
    wrapper = tmp_path / f"{name}.exe"
    source = tmp_path / f"{name}.cs"
    env_lines = "\n".join(
        f"psi.EnvironmentVariables[{json.dumps(key)}] = {json.dumps(value)};" for key, value in env.items()
    )
    text = (
        _WRAPPER_CS.replace("__SCRIPT__", json.dumps(str(script)))
        .replace("__PYTHON__", json.dumps(sys.executable))
        .replace("__ENV__", env_lines)
    )
    if wrapper.exists() and source.exists() and source.read_text(encoding="utf-8") == text:
        return wrapper  # compiled by an earlier process of this test (a crash worker shares the folder)
    source.write_text(text, encoding="utf-8")
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    subprocess.run(  # noqa: S603  # B-874: fixed compiler path from WINDIR, no shell
        [str(csc), "/nologo", f"/out:{wrapper}", str(source)], check=True, capture_output=True
    )
    return wrapper
