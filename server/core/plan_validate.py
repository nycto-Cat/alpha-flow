"""Plan-time tool catalog + validation (anti-hallucination)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from server.core.roles import RoleDef, get_role, load_roles
from server.core.tools import OPENAI_TOOL_SCHEMAS, TOOL_HANDLERS, sync_demo_tools

EXPERT_ROLE_IDS = (
    "data_analyst",
    "fundamental_researcher",
    "technical_analyst",
    "quant_researcher",
    "sentiment_monitor",
)

TOOL_NAME_HARD_RULE = (
    "工具名必须从清单中原样复制，禁止创造、拼接、推测工具名"
    "（例如禁止 batch_get_quotes / query_quotes_batch 等未登记名称；"
    "多标的行情请用 batch_query_quote）。"
)


@dataclass
class PlanToolIssue:
    step_id: int
    role: str
    tool: str
    kind: Literal["missing", "unauthorized", "date_mismatch"]
    message: str


def _schema_index() -> dict[str, dict[str, Any]]:
    sync_demo_tools()
    out: dict[str, dict[str, Any]] = {}
    for s in OPENAI_TOOL_SCHEMAS:
        fn = s.get("function") or {}
        name = fn.get("name")
        if name:
            out[str(name)] = fn
    return out


def registered_tool_names() -> set[str]:
    sync_demo_tools()
    return set(TOOL_HANDLERS.keys())


def tool_one_liner(name: str, fn: dict[str, Any] | None = None) -> str:
    if fn is None:
        fn = _schema_index().get(name) or {}
    desc = str(fn.get("description") or "").strip() or "（无说明）"
    # one sentence
    if "。" in desc:
        desc = desc.split("。", 1)[0] + "。"
    elif len(desc) > 80:
        desc = desc[:77] + "…"
    return desc


def tool_params_compact(fn: dict[str, Any] | None) -> str:
    if not fn:
        return "{}"
    params = fn.get("parameters") or {}
    try:
        return json.dumps(params, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return "{}"


def format_role_tool_lines(role: RoleDef, *, schemas: dict[str, dict[str, Any]] | None = None) -> list[str]:
    schemas = schemas or _schema_index()
    registered = registered_tool_names()
    lines: list[str] = []
    for name in role.allowed_tools:
        if name not in registered:
            continue
        fn = schemas.get(name) or {"description": name, "parameters": {}}
        lines.append(
            f"  - `{name}`: {tool_one_liner(name, fn)} 参数schema={tool_params_compact(fn)}"
        )
    return lines


def build_planning_tool_catalog() -> str:
    """Inject into strategy_manager plan system prompt — precise per-role catalog."""
    load_roles()
    schemas = _schema_index()
    blocks = [
        "## 各角色可用工具目录（精确）",
        TOOL_NAME_HARD_RULE,
        "每步 role 必须是下列专家之一；tool 可空；若填写 tool 则必须属于该角色清单且已注册。",
    ]
    for rid in EXPERT_ROLE_IDS:
        role = get_role(rid)
        lines = format_role_tool_lines(role, schemas=schemas)
        blocks.append(f"### {role.id}（{role.name}）")
        if lines:
            blocks.extend(lines)
        else:
            blocks.append("  - （当前无已注册可用工具）")
    return "\n".join(blocks)


def legal_tools_for_role(role_id: str) -> list[str]:
    load_roles()
    role = get_role(role_id)
    registered = registered_tool_names()
    return [t for t in role.allowed_tools if t in registered]


def format_legal_tools_feedback(role_id: str) -> str:
    load_roles()
    role = get_role(role_id)
    schemas = _schema_index()
    lines = format_role_tool_lines(role, schemas=schemas)
    header = f"角色 `{role.id}`（{role.name}）合法工具清单："
    if not lines:
        return header + "（无）"
    return header + "\n" + "\n".join(lines)


def validate_plan_tools(steps: list[Any]) -> list[PlanToolIssue]:
    """Each step.tool must be registered AND in role.allowed_tools."""
    load_roles()
    registered = registered_tool_names()
    issues: list[PlanToolIssue] = []
    for step in steps:
        tool = getattr(step, "tool", None)
        if not tool:
            continue
        role_id = str(getattr(step, "role", "data_analyst") or "data_analyst")
        step_id = int(getattr(step, "id", 0) or 0)
        role = get_role(role_id)
        if tool not in registered:
            issues.append(
                PlanToolIssue(
                    step_id=step_id,
                    role=role_id,
                    tool=str(tool),
                    kind="missing",
                    message=f"工具 {tool} 不存在（规划幻觉），步骤失败",
                )
            )
            continue
        allowed = list(role.allowed_tools or [])
        if allowed and tool not in allowed:
            issues.append(
                PlanToolIssue(
                    step_id=step_id,
                    role=role_id,
                    tool=str(tool),
                    kind="unauthorized",
                    message=f"角色 {role.name} 无权调用工具 {tool}",
                )
            )
    issues.extend(validate_composite_flow_dates(steps))
    return issues


def validate_composite_flow_dates(steps: list[Any]) -> list[PlanToolIssue]:
    """Composite pick: capital_flow_rank end/date vs rank_by_composite date must match."""
    flow_step = None
    comp_step = None
    for step in steps:
        tool = getattr(step, "tool", None)
        if tool == "capital_flow_rank":
            flow_step = step
        elif tool == "rank_by_composite":
            comp_step = step
    if not flow_step or not comp_step:
        return []

    flow_args = getattr(flow_step, "arguments", None) or {}
    comp_args = getattr(comp_step, "arguments", None) or {}
    flow_date = (
        flow_args.get("end")
        or flow_args.get("end_date")
        or flow_args.get("date")
        or flow_args.get("as_of")
    )
    comp_date = comp_args.get("date") or comp_args.get("date_s") or comp_args.get("as_of")

    # Both omitted → runtime intersect_rankings aligns; OK
    if not flow_date and not comp_date:
        return []
    # Only one side dated → reject (force unify)
    if bool(flow_date) != bool(comp_date):
        return [
            PlanToolIssue(
                step_id=int(getattr(comp_step, "id", 0) or 0),
                role=str(getattr(comp_step, "role", "data_analyst")),
                tool="rank_by_composite",
                kind="date_mismatch",
                message=(
                    "复合选股计划中资金流排行与因子打分的截至日必须同时指定或同时省略；"
                    "请统一为同一交易日（建议最近共同交易日），"
                    "或省略 date/end 交给 intersect_rankings 自动对齐。"
                ),
            )
        ]
    fd = str(flow_date)[:10]
    cd = str(comp_date)[:10]
    if fd != cd:
        return [
            PlanToolIssue(
                step_id=int(getattr(comp_step, "id", 0) or 0),
                role=str(getattr(comp_step, "role", "data_analyst")),
                tool="rank_by_composite",
                kind="date_mismatch",
                message=(
                    f"复合选股时间口径不一致：资金流 end/date={fd}，"
                    f"rank_by_composite date={cd}；请统一为同一交易日"
                    "（建议最近共同交易日）。"
                ),
            )
        ]
    return []


def build_replan_feedback(issues: list[PlanToolIssue]) -> str:
    """User-message appendix for one replan attempt."""
    date_issues = [i for i in issues if i.kind == "date_mismatch"]
    other = [i for i in issues if i.kind != "date_mismatch"]
    parts: list[str] = []
    if date_issues:
        parts.append("【规划校验失败 — 时间口径不一致，必须重新规划】")
        for iss in date_issues:
            parts.append(f"- 步骤{iss.step_id}：{iss.message}")
    if other:
        parts.append("【规划校验失败 — 必须重新规划】")
        parts.append("上一步计划中存在非法工具，必须从下列清单选择：")
        seen_roles: set[str] = set()
        for iss in other:
            parts.append(f"- 步骤{iss.step_id}：{iss.message}")
            if iss.role not in seen_roles:
                parts.append(format_legal_tools_feedback(iss.role))
                seen_roles.add(iss.role)
        parts.append(TOOL_NAME_HARD_RULE)
    parts.append('只输出 JSON：{"steps":[...]}')
    return "\n".join(parts)


def classify_tool_access(tool: str, role_id: str) -> PlanToolIssue | None:
    """Execution-time check — same messages as plan validation."""
    load_roles()
    registered = registered_tool_names()
    role = get_role(role_id)
    if tool not in registered:
        return PlanToolIssue(
            step_id=0,
            role=role_id,
            tool=tool,
            kind="missing",
            message=f"工具 {tool} 不存在（规划幻觉），步骤失败",
        )
    allowed = list(role.allowed_tools or [])
    if allowed and tool not in allowed:
        return PlanToolIssue(
            step_id=0,
            role=role_id,
            tool=tool,
            kind="unauthorized",
            message=f"角色 {role.name} 无权调用工具 {tool}",
        )
    return None


def is_successful_tool_result(tr: Any) -> bool:
    """True when tool returned usable data (not plan/exec failure)."""
    data = getattr(tr, "data", None)
    summary = str(getattr(tr, "summary", "") or "")
    source = str(getattr(tr, "source", "") or "")
    if isinstance(data, dict):
        if data.get("error") or data.get("plan_failed") or data.get("skipped"):
            return False
        # batch: require at least one ok item if present
        if "ok_count" in data and int(data.get("ok_count") or 0) <= 0:
            return False
    if "规划幻觉" in summary or "无权调用" in summary:
        return False
    if source == "alphaflow.tools" and summary.startswith("未知工具"):
        return False
    return True
