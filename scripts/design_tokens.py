#!/usr/bin/env python3
"""从 design/ 下的两份定义生成 iOS（MobileCore）的设计变量和共享文案（docs/DESIGN_SYSTEM.md，ADR-017）。

- design/tokens.json → iPhone 的 mobile/ios/Packages/MobileCore/Sources/MobileCore/DesignTokens.swift
- design/copy.json → iPhone 的 mobile/ios/Packages/MobileCore/Sources/MobileCore/Copy.swift

注：0.3.x 桌面端与 Web 已收敛到 frontend/packages/ui/src/styles/tokens.css（及 desktop-dev/native-theme.css），
根目录旧版 v0.2 desktop/src/ 已退役，不再生成 desktop/src/styles/tokens.css 与 copy.generated.ts。

改变量或文案只改 JSON，然后运行 ``python scripts/design_tokens.py``。
``--check`` 只比对不写入：生成结果和仓库里的文件不一致时退出码为 1（测试与 CI 用）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "design" / "tokens.json"
SWIFT_OUT = ROOT / "mobile" / "ios" / "Packages" / "MobileCore" / "Sources" / "MobileCore" / "DesignTokens.swift"
COPY_SOURCE = ROOT / "design" / "copy.json"
COPY_SWIFT_OUT = SWIFT_OUT.with_name("Copy.swift")

# Swift 侧按分组输出成枚举；桌面端专用的布局宽度、字体栈、阴影和渐变不进手机端。
SWIFT_NUMERIC_GROUPS = {
    "字号": ("VCFontSize", "size-"),
    "字重": ("VCFontWeight", "weight-"),
    "间距": ("VCSpace", ""),
    "圆角": ("VCRadius", "radius-"),
    "图标与控件尺寸": ("VCControl", ""),
}

_HEX = re.compile(r"^#([0-9a-fA-F]{6})$")
_RGBA = re.compile(r"^rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9.]+)\s*\)$")


def load(path: Path = SOURCE) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1 or not isinstance(data.get("groups"), list):
        raise ValueError("design/tokens.json 版本或结构不对")
    names: set[str] = set()
    for group in data["groups"]:
        for name, value in group["tokens"].items():
            if not re.fullmatch(r"[a-z][a-z0-9-]*", name) or name in names:
                raise ValueError(f"变量名不合法或重复：{name}")
            names.add(name)
            if isinstance(value, dict) and set(value) != {"light", "dark"}:
                raise ValueError(f"{name} 的主题值只能有 light 和 dark")
    return data


def _light(value) -> str:
    return value["light"] if isinstance(value, dict) else value


def _rgba(value: str) -> tuple[float, float, float, float] | None:
    if m := _HEX.match(value):
        raw = m.group(1)
        return (int(raw[0:2], 16) / 255, int(raw[2:4], 16) / 255, int(raw[4:6], 16) / 255, 1.0)
    if m := _RGBA.match(value):
        return (int(m.group(1)) / 255, int(m.group(2)) / 255, int(m.group(3)) / 255, float(m.group(4)))
    return None


def _camel(name: str) -> str:
    head, *rest = name.split("-")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _num(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") if value % 1 else str(int(value))


def _rgba_swift(c: tuple[float, float, float, float]) -> str:
    return f"RGBA({_num(round(c[0], 4))}, {_num(round(c[1], 4))}, {_num(round(c[2], 4))}, {_num(c[3])})"


def render_swift(data: dict) -> str:
    out = [
        "// 由 design/tokens.json 生成（python scripts/design_tokens.py），不要手改。",
        "// 唯一数据源在 design/tokens.json（ADR-017）；0.3.x 桌面端与 Web 使用 frontend/packages/ui/src/styles/tokens.css。",
        "// 只有纯色、字号、字重、间距、圆角和控件尺寸；桌面端专用的布局宽度、字体栈、阴影、渐变不在这里。",
        "",
        "/// 一个颜色在浅色和深色下的取值（sRGB，0–1）。SwiftUI 的 `Color` 见 DesignTokens+SwiftUI.swift。",
        "public struct RGBA: Sendable, Equatable {",
        "    public let red: Double, green: Double, blue: Double, alpha: Double",
        "    public init(_ red: Double, _ green: Double, _ blue: Double, _ alpha: Double = 1) {",
        "        self.red = red; self.green = green; self.blue = blue; self.alpha = alpha",
        "    }",
        "}",
        "",
        "public struct ThemeColor: Sendable, Equatable {",
        "    public let light: RGBA, dark: RGBA",
        "    public init(light: RGBA, dark: RGBA) { self.light = light; self.dark = dark }",
        "}",
        "",
        "public enum VCColor {",
    ]
    for group in data["groups"]:
        colors = []
        for name, value in group["tokens"].items():
            light = _rgba(_light(value))
            dark = _rgba(value["dark"]) if isinstance(value, dict) else light
            if light is not None and dark is not None:
                colors.append((name, light, dark))
        if colors:
            out.append(f"    // {group['title']}")
            for name, light, dark in colors:
                out.append(f"    public static let {_camel(name)} = ThemeColor(light: {_rgba_swift(light)}, dark: {_rgba_swift(dark)})")
    out.append("}")
    for group in data["groups"]:
        key = next((k for k in SWIFT_NUMERIC_GROUPS if group["title"].startswith(k)), None)
        if key is None:
            continue
        enum, prefix = SWIFT_NUMERIC_GROUPS[key]
        out += ["", f"/// {group['title']}", f"public enum {enum} {{"]
        for name, value in group["tokens"].items():
            raw = _light(value)
            m = re.fullmatch(r"(\d+(?:\.\d+)?)(px)?", raw)
            if not m:
                continue
            ident = _camel(name[len(prefix):] if prefix and name.startswith(prefix) else name)
            out.append(f"    public static let {ident}: Double = {_num(float(m.group(1)))}")
        out.append("}")
    return "\n".join(out) + "\n"


_COPY_KEY = re.compile(r"[a-z][a-z0-9_]*")


def load_copy(path: Path = COPY_SOURCE) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1 or not isinstance(data.get("groups"), list):
        raise ValueError("design/copy.json 版本或结构不对")
    names: set[str] = set()
    for group in data["groups"]:
        name, strings = group.get("name"), group.get("strings")
        if not isinstance(name, str) or not _COPY_KEY.fullmatch(name) or name in names:
            raise ValueError(f"文案分组名不合法或重复：{name}")
        names.add(name)
        if not isinstance(strings, dict) or not strings:
            raise ValueError(f"{name} 没有文案")
        fallback = group.get("fallback", {})
        if not isinstance(fallback, dict) or not set(fallback) <= {"missing", "unknown"} \
                or ("unknown" in fallback and "missing" not in fallback):
            raise ValueError(f"{name} 的 fallback 只能有 missing 和 unknown，且有 unknown 时必须有 missing")
        if fallback and set(strings) & {"missing", "unknown", "table", "label"}:
            raise ValueError(f"{name} 有 fallback 时文案键不能叫 missing / unknown / table / label")
        for key, text in {**strings, **fallback}.items():
            if not _COPY_KEY.fullmatch(key) or not isinstance(text, str) or not text.strip():
                raise ValueError(f"{name}.{key} 的键或文案不合法")
    return data


def _pascal(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in name.split("_"))


def _snake_camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def render_copy_swift(data: dict) -> str:
    out = [
        "// 由 design/copy.json 生成（python scripts/design_tokens.py），不要手改。",
        "// 唯一数据源在 design/copy.json（ADR-017）。",
        "",
        "public enum VCCopy {",
    ]
    for index, group in enumerate(data["groups"]):
        if index:
            out.append("")
        out.append(f"    /// {group['title']}")
        out.append(f"    public enum {_pascal(group['name'])} {{")
        out += [f"        public static let {_snake_camel(key)} = {_quote(text)}" for key, text in group["strings"].items()]
        fallback = group.get("fallback")
        if fallback:
            missing = fallback["missing"]
            pairs = ", ".join(f"{_quote(key)}: {_quote(text)}" for key, text in group["strings"].items())
            out += [
                f"        public static let missing = {_quote(missing)}",
                f"        public static let unknown = {_quote(fallback.get('unknown', missing))}",
                f"        public static let table: [String: String] = [{pairs}]",
                "        /// 按服务端字段值取文案：没有这个字段用 missing，不认识的值用 unknown。",
                "        public static func label(_ value: String?) -> String {",
                "            guard let value else { return missing }",
                "            return table[value] ?? unknown",
                "        }",
            ]
        out.append("    }")
    out.append("}")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="只比对，不写文件")
    args = parser.parse_args(argv)
    data, copy = load(), load_copy()
    outputs = {SWIFT_OUT: render_swift(data), COPY_SWIFT_OUT: render_copy_swift(copy)}
    stale = [path for path, text in outputs.items()
             if not path.is_file() or path.read_text(encoding="utf-8") != text]
    if args.check:
        for path in stale:
            print(f"过期：{path.relative_to(ROOT)}（运行 python scripts/design_tokens.py 重新生成）", file=sys.stderr)
        return 1 if stale else 0
    for path in stale:
        path.write_text(outputs[path], encoding="utf-8")
        print(f"已生成 {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
