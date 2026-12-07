"""设计变量与文案生成器检查（ADR-017）：design/tokens.json 与 design/copy.json 生成 iOS MobileCore Swift 代码。"""
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _module():
    spec = importlib.util.spec_from_file_location("design_tokens", ROOT / "scripts" / "design_tokens.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generated_files_are_up_to_date():
    # 有人手改了 DesignTokens.swift / Copy.swift，或改了 JSON 没重新生成，这里会红
    assert _module().main(["--check"]) == 0


def test_swift_carries_every_color_and_numeric_token():
    tokens = _module()
    data = tokens.load()
    swift = tokens.render_swift(data)
    for group in data["groups"]:
        numeric_key = next((k for k in tokens.SWIFT_NUMERIC_GROUPS if group["title"].startswith(k)), None)
        for name, value in group["tokens"].items():
            light = value["light"] if isinstance(value, dict) else value
            rgba = tokens._rgba(light)
            if rgba is not None:
                assert re.search(rf"static let {tokens._camel(name)} = ThemeColor\(light: RGBA\(", swift), name
            elif numeric_key is not None:
                _, prefix = tokens.SWIFT_NUMERIC_GROUPS[numeric_key]
                m = re.fullmatch(r"(\d+(?:\.\d+)?)(px)?", light)
                if m:
                    ident = tokens._camel(name[len(prefix):] if prefix and name.startswith(prefix) else name)
                    assert re.search(rf"static let {ident}: Double = ", swift), name


@pytest.mark.parametrize("patch", [{"version": 2}, {"groups": "x"}])
def test_bad_source_is_rejected(tmp_path, patch):
    data = json.loads((ROOT / "design" / "tokens.json").read_text(encoding="utf-8"))
    data.update(patch)
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        _module().load(path)


def test_duplicate_or_partial_theme_values_are_rejected(tmp_path):
    data = json.loads((ROOT / "design" / "tokens.json").read_text(encoding="utf-8"))
    data["groups"][0]["tokens"]["bg"] = {"light": "#ffffff"}
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        _module().load(path)


def test_shared_copy_reaches_ios_swift():
    # design/copy.json 的每条文案都在 iPhone 的 Copy.swift 里，而且一字不差
    tokens = _module()
    copy = tokens.load_copy()
    swift = tokens.render_copy_swift(copy)
    for group in copy["groups"]:
        for key, text in group["strings"].items():
            assert f"public static let {tokens._snake_camel(key)} = {json.dumps(text, ensure_ascii=False)}" in swift
        fallback = group.get("fallback")
        if fallback:
            unknown = fallback.get("unknown", fallback["missing"])
            assert f"public static let missing = {json.dumps(fallback['missing'], ensure_ascii=False)}" in swift
            assert f"public static let unknown = {json.dumps(unknown, ensure_ascii=False)}" in swift


@pytest.mark.parametrize("mutate", [
    lambda data: data["groups"].append(dict(data["groups"][0])),                      # 分组名重复
    lambda data: data["groups"][0]["strings"].update({"Bad-Key": "x"}),              # 键不合法
    lambda data: data["groups"][3].update({"fallback": {"unknown": "x"}}),           # 有 unknown 没有 missing
    lambda data: data["groups"][3]["strings"].update({"label": "x"}),                # 和生成的函数名冲突
    lambda data: data["groups"][0]["strings"].update({"chat": " "}),                 # 空文案
])
def test_bad_copy_is_rejected(tmp_path, mutate):
    data = json.loads((ROOT / "design" / "copy.json").read_text(encoding="utf-8"))
    mutate(data)
    path = tmp_path / "copy.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        _module().load_copy(path)
