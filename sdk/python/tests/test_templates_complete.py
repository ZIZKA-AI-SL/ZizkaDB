"""`zizkadb init` prints next steps; every file they name must exist."""

from __future__ import annotations

import argparse
import ast
import re

import pytest

from zizkadb import cli

# import name -> PyPI name, where they differ
PACKAGES = {
    "dotenv": "python-dotenv",
    "livekit": "livekit-agents",
    "zizkadb": "zizkadb-sdk",
    "langchain_core": "langchain-openai",  # installed with it
}


@pytest.mark.parametrize("template", cli.TEMPLATES)
def test_template_is_complete(template, tmp_path, capsys):
    dest = tmp_path / "app"
    cli.cmd_init(argparse.Namespace(name=str(dest), template=template))
    printed = capsys.readouterr().out

    assert (dest / ".env.example").is_file()
    assert (dest / "requirements.txt").is_file()
    if "python agent.py" not in printed:
        return

    requirements = set(re.findall(r"^([A-Za-z0-9-]+)", (dest / "requirements.txt").read_text(), re.M))
    tree = ast.parse((dest / "agent.py").read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    for module in {m.split(".")[0] for m in imported}:
        if module in __import__("sys").stdlib_module_names:
            continue
        assert PACKAGES.get(module, module.replace("_", "-")) in requirements, module
