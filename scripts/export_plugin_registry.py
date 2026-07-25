#!/usr/bin/env python3
"""Export runtime plugin registry → plugins.spec/PLUGIN_REGISTRY.md.

Single source of truth: server.plugins.registry.get_plugins().
Do not hand-edit PLUGIN_REGISTRY.md — regenerate with this script.

  uv run --no-sync python scripts/export_plugin_registry.py
  uv run --no-sync python scripts/export_plugin_registry.py --check   # exit 1 if drift
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "plugins.spec" / "PLUGIN_REGISTRY.md"

# Category display order
_CAT_ORDER = ("data", "news", "compute", "execution", "notify")


def _tool_names(p) -> str:
    names = [t.name for t in p.tools()]
    return ", ".join(names) if names else "—"


def _env_keys(p) -> str:
    keys = list(p.spec.env_keys or [])
    return ", ".join(keys) if keys else "—"


def _status_cell(p) -> str:
    st = p.spec.status
    if st == "active":
        cell = "**active**"
    else:
        cell = st
    if not p.spec.enabled_by_default:
        cell += "（默认禁用）"
    return cell


def _freshness_line(p) -> str:
    try:
        fr = p.freshness()
    except Exception as exc:  # noqa: BLE001
        return f"error: {exc}"
    bits = [f"category=`{fr.category}`", f"status=`{fr.status}`"]
    if fr.detail:
        bits.append(fr.detail.replace("|", "/").replace("\n", " "))
    return "；".join(bits)


def render_markdown(plugins: list) -> str:
    # Stable sort: category order then name
    cat_rank = {c: i for i, c in enumerate(_CAT_ORDER)}

    def _key(p):
        return (cat_rank.get(p.spec.category, 99), p.spec.name)

    plugins = sorted(plugins, key=_key)

    lines: list[str] = [
        "# AlphaFlow 插件注册表",
        "",
        "> **本文件由脚本生成，禁止手改。**",
        "> 生成命令：`uv run --no-sync python scripts/export_plugin_registry.py`",
        "> 运行时单一事实源：`server/plugins/registry.py` → `get_plugins()`；契约：`server/plugins/base.py`。",
        "",
        "## 清单总览",
        "",
        "| 插件 | 分类 | 状态 | 关键工具 | 所需 .env | 新鲜度口径 |",
        "|---|---|---|---|---|---|",
    ]
    for p in plugins:
        lines.append(
            "| {name} | {cat} | {status} | {tools} | {env} | {fresh} |".format(
                name=p.spec.name,
                cat=p.spec.category,
                status=_status_cell(p),
                tools=_tool_names(p),
                env=_env_keys(p),
                fresh=_freshness_line(p),
            )
        )

    lines.extend(
        [
            "",
            "## 契约摘要",
            "",
            "- 所有工具返回 `ToolResult`：`data` / `summary` / `source` / `data_asof`（强制）",
            "- 每个插件实现 `tools()` / `handlers()` / `healthcheck()` / `freshness()`",
            "- 新鲜度巡检 job 每 30min 调用各插件 `freshness()`，写入 `data_source_status`",
            "- 前端插件页直接读取 `GET /api/plugins`（运行时注册表），不读本文档",
            "",
            "## 规格文件",
            "",
        ]
    )
    for p in plugins:
        lines.append(f"- [{p.spec.name}](specs/{p.spec.name}.md)")
    lines.extend(
        [
            "",
            "## 数据源选型原则",
            "",
            "- **全部数据源必须免费可用**：akshare、巨潮资讯、腾讯、新浪、乐咕、百度等公开接口。",
            "- **付费源不纳入规划**：Tushare / Wind / iFinD 等不进入插件注册表与路线图。",
            "- **历史说明**：`tushare_bridge` 已于 **v1.0 前移除**——"
            "依赖付费积分与 Token，与本平台「免费可复现」原则冲突；"
            "基本面/财务改由 `akshare_bridge.query_financials` 等免费链路承担。",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Export PLUGIN_REGISTRY.md from runtime registry")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Compare generated content to existing file; exit 1 on drift",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT,
        help=f"Output path (default: {OUT})",
    )
    args = parser.parse_args()

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from server.plugins.registry import get_plugins

    plugins = get_plugins(force=True)
    text = render_markdown(plugins)
    out: Path = args.out

    if args.check:
        if not out.exists():
            print(f"MISSING: {out}", file=sys.stderr)
            return 1
        existing = out.read_text(encoding="utf-8")
        if existing.replace("\r\n", "\n") != text.replace("\r\n", "\n"):
            print(f"DRIFT: {out} differs from runtime registry", file=sys.stderr)
            return 1
        print(f"OK: {out} matches runtime registry ({len(plugins)} plugins)")
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {out} ({len(plugins)} plugins)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
