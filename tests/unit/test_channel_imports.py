import pytest

from src.agents.channel_imports import imported_names


def test_python_aliases_multiline_and_order_without_running_source():
    source = '''raise RuntimeError("must not execute")
def price():
    from pricing import (
        line_amount as charge,
        discount,
    )
import os, pricing as p
from pricing import *
'''
    assert imported_names("pricing.py", "app.py", source) == [
        (3, "line_amount"), (3, "discount"), (7, "pricing"),
    ]


def test_python_full_module_sibling_and_package_relative_imports():
    target = "src/workflow/members/channel_request.py"
    source = """from src.workflow.members.channel_request import expectation
from ..workflow.members.channel_request import decide as plan
from ..workflow.members import channel_request as request
import src.workflow.members.channel_request as req
from .channel_request import wrong_package
from channel_request import wrong_absolute
from ...src.workflow.members.channel_request import above_root
"""
    assert imported_names(target, "src/web/app_channel_agents.py", source) == [
        (1, "expectation"), (2, "decide"), (3, "channel_request"), (4, "channel_request"),
    ]
    assert imported_names(target, "src/workflow/members/tools.py", "from . import channel_request as cr") == [
        (1, "channel_request"),
    ]
    assert imported_names("src/pkg/__init__.py", "src/pkg/cli.py", "from . import thing") == [(1, "thing")]


def test_python_rejects_comments_strings_and_invalid_syntax():
    source = '''# from pricing import count
doc = """
from pricing import amount
"""
fake = "import pricing"
from other.pricing import price
'''
    assert imported_names("pricing.py", "cli.py", source) == []
    assert imported_names("pricing.py", "cli.py", "from pricing import (") == []
    assert imported_names("pricing.py", "cli.py", "from .pricing import charge") == []


def test_limits_are_applied_before_parsing_and_after_matching(monkeypatch):
    source = "from pricing import a, b, c, d, e, f, g"
    assert imported_names("pricing.py", "cli.py", source) == [(1, name) for name in "abcdef"]
    assert not imported_names("pricing.py", "cli.py", "from pricing import " + "x" * 1024)
    monkeypatch.setattr("src.agents.channel_imports.ast.parse", lambda *_: pytest.fail("oversized input"))
    assert not imported_names("pricing.py", "cli.py", source + "\n#" + "价" * 33000)
    assert not imported_names("pricing.py", "cli.py", source + "\n#" + "x" * 100000)


def test_static_relative_typescript_imports_skip_comments_and_stop_before_templates():
    source = '''"use client";
import React from "react";
/* import {hidden} from "../pricing"; */
import type { Amount } from "../pricing";
import {
  lineAmount as charge, type Price
} from "../pricing.ts"
import * as cost from "../pricing";
import {other} from "./pricing";
const example = `
import {hidden} from "../pricing";
`;
'''
    assert imported_names("lib/pricing.ts", "lib/views/app.tsx", source) == [
        (4, "Amount"), (5, "lineAmount"), (5, "Price"), (8, "pricing"),
    ]


def test_javascript_mixed_import_and_matching_only_exact_path():
    source = """import View, { useValue } from "ui"
import "./styles.css"
import price, { total as amount } from "./pricing.js";
import cost from "./extra/pricing"
"""
    assert imported_names("app/pricing.js", "app/main.jsx", source) == [(3, "pricing"), (3, "total")]


@pytest.mark.parametrize("target,caller", [
    ("pricing.py", "pricing.py"), ("../pricing.py", "cli.py"),
    ("pricing.py", "/cli.py"), ("pricing.py", "cli.js"), ("pricing.txt", "cli.txt"),
])
def test_rejects_self_imports_invalid_paths_and_unrelated_languages(target, caller):
    assert not imported_names(target, caller, "import pricing")
