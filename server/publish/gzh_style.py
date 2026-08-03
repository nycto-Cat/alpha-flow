"""WeChat official-account inline HTML renderer (self-developed, no external skill)."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any

import mistune
from mistune import Markdown

from server.publish.validate import AI_LABEL, DISCLAIMER, ValidationIssue, ValidationResult

# Theme「玄金·日报」
COLOR_INK = "#333333"
COLOR_GOLD = "#C9A254"
COLOR_DARK = "#1A1712"
COLOR_MUTED = "#999999"
COLOR_LIGHT = "#E3DCC8"
COLOR_ZEBRA = "#FAF7F0"

FORBIDDEN_TAGS = re.compile(r"<\s*(script|style|link|iframe|form|input)\b", re.I)
IMG_SRC_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)
PENDING_PREFIX = "PENDING:"
WECHAT_IMG_HOST = "mmbiz.qpic.cn"


@dataclass
class HtmlValidationResult:
    ok: bool
    issues: list[ValidationIssue] = field(default_factory=list)


def _span(text: str, *, style: str) -> str:
    return f'<span leaf="">{html.escape(text)}</span>' if not style else (
        f'<span leaf="" style="{style}">{html.escape(text)}</span>'
    )


def _wrap_block(inner: str, *, style: str) -> str:
    return f'<section style="{style}">{inner}</section>'


def _ai_card() -> str:
    inner = _span(AI_LABEL, style=f"color:{COLOR_LIGHT};font-size:14px;line-height:1.75;")
    return _wrap_block(
        inner,
        style=(
            f"background:{COLOR_DARK};border:1px solid {COLOR_GOLD};"
            f"border-radius:8px;padding:16px 20px;margin:0 0 20px;"
        ),
    )


def _disclaimer_card() -> str:
    inner = _span(DISCLAIMER, style=f"color:{COLOR_LIGHT};font-size:13px;line-height:1.75;")
    return _wrap_block(
        inner,
        style=(
            f"background:{COLOR_DARK};border:1px solid {COLOR_GOLD};"
            f"border-radius:8px;padding:16px 20px;margin:24px 0 0;"
        ),
    )


class _GzhRenderer(mistune.HTMLRenderer):
    def __init__(self, images: dict[str, str]) -> None:
        super().__init__()
        self._images = images

    def heading(self, text: str, level: int, **attrs: Any) -> str:
        if level == 1:
            bar = f'<span style="display:inline-block;width:3px;height:18px;background:{COLOR_GOLD};margin-right:8px;vertical-align:middle;"></span>'
            title = f'<strong style="color:{COLOR_DARK};font-size:18px;">{text}</strong>'
            return (
                f'<section style="margin:24px 0 12px;">{bar}{title}</section>'
            )
        return f'<section style="margin:16px 0 8px;font-weight:bold;color:{COLOR_DARK};font-size:16px;">{text}</section>'

    def paragraph(self, text: str) -> str:
        return (
            f'<p style="margin:0 0 14px;color:{COLOR_INK};font-size:16px;line-height:1.75;">'
            f'<span leaf="">{text}</span></p>'
        )

    def list_item(self, text: str) -> str:
        return (
            f'<li style="margin:0 0 8px;color:{COLOR_INK};font-size:16px;line-height:1.75;">'
            f'<span leaf="">{text}</span></li>'
        )

    def list(self, body: str, ordered: bool, **attrs: Any) -> str:
        tag = "ol" if ordered else "ul"
        return f'<{tag} style="margin:0 0 14px;padding-left:22px;">{body}</{tag}>'

    def block_quote(self, text: str) -> str:
        return (
            f'<blockquote style="margin:12px 0;padding:12px 16px;border-left:3px solid {COLOR_GOLD};'
            f'background:{COLOR_ZEBRA};color:{COLOR_INK};font-size:15px;line-height:1.75;">'
            f'{text}</blockquote>'
        )

    def image(self, text: str, url: str, title: str | None = None) -> str:
        key = url
        if url.startswith("chart:"):
            key = url.split(":", 1)[1]
        elif url.startswith("cover"):
            key = "cover"
        local = self._images.get(key, "")
        src = f"{PENDING_PREFIX}{key}" if local else ""
        alt = html.escape(text or key)
        if not src:
            return f"<!-- stripped image {alt} -->"
        return (
            f'<p style="margin:12px 0;text-align:center;">'
            f'<img src="{src}" alt="{alt}" '
            f'style="max-width:100%;border-radius:6px;" />'
            f"</p>"
        )

    def table(self, header: str, body: str) -> str:
        return (
            f'<table style="width:100%;border-collapse:collapse;margin:16px 0;font-size:14px;">'
            f"<thead>{header}</thead><tbody>{body}</tbody></table>"
        )

    def table_head(self, text: str) -> str:
        return (
            f'<tr style="background:{COLOR_DARK};color:#fff;">{text}</tr>'
        )

    def table_row(self, text: str) -> str:
        return f'<tr style="background:{COLOR_ZEBRA};">{text}</tr>'

    def table_cell(self, text: str, align: str | None = None, head: bool = False) -> str:
        weight = "font-weight:bold;" if head else ""
        color = f"color:#fff;" if head else f"color:{COLOR_INK};"
        return (
            f'<td style="padding:8px 12px;border:1px solid #eee;{weight}{color}">'
            f'<span leaf="">{text}</span></td>'
        )

    def strong(self, text: str) -> str:
        return f'<strong style="color:{COLOR_GOLD};">{text}</strong>'

    def emphasis(self, text: str) -> str:
        return f"<em>{text}</em>"

    def codespan(self, text: str) -> str:
        return f'<code style="background:#f5f5f5;padding:2px 4px;border-radius:3px;">{text}</code>'


def _inject_stock_charts(md: str, images: dict[str, str]) -> str:
    """Append chart markdown after stock headings if missing."""
    out = md
    for key in images:
        if key == "cover":
            continue
        token = f"chart:{key}"
        if token not in out and f"]({key})" not in out:
            out += f"\n\n![{key}走势]({token})\n"
    return out


def render_gzh_html(md: str, images: dict[str, str] | None = None) -> str:
    """Convert Markdown to fully inline-styled WeChat HTML."""
    images = images or {}
    body_md = _inject_stock_charts(md, images)
    renderer = _GzhRenderer(images)
    md_parser: Markdown = mistune.create_markdown(renderer=renderer, plugins=["table"])
    body_html = str(md_parser(body_md))

    wrapper_style = (
        f"background:#fff;color:{COLOR_INK};font-size:16px;line-height:1.75;"
        f"padding:20px 16px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
    )
    return (
        f'<section style="{wrapper_style}">'
        f"{_ai_card()}"
        f"{body_html}"
        f"{_disclaimer_card()}"
        f"</section>"
    )


def validate_gzh_html(html_text: str, *, allow_pending: bool = True) -> HtmlValidationResult:
    issues: list[ValidationIssue] = []
    if FORBIDDEN_TAGS.search(html_text):
        issues.append(ValidationIssue("ERROR", "含禁用 HTML 标签"))

    if "<style" in html_text.lower() or "<link" in html_text.lower():
        issues.append(ValidationIssue("ERROR", "含非内联样式标签"))

    for src in IMG_SRC_RE.findall(html_text):
        if src.startswith(PENDING_PREFIX):
            if not allow_pending:
                issues.append(ValidationIssue("ERROR", f"图片未上传：{src}"))
            continue
        if WECHAT_IMG_HOST not in src:
            issues.append(ValidationIssue("ERROR", f"外链图片：{src}"))

    open_tags = len(re.findall(r"<section\b", html_text, re.I))
    close_tags = len(re.findall(r"</section>", html_text, re.I))
    if open_tags != close_tags:
        issues.append(ValidationIssue("WARN", "section 标签可能未闭合"))

    ok = not any(i.level == "ERROR" for i in issues)
    return HtmlValidationResult(ok=ok, issues=issues)


def replace_pending_images(html_text: str, uploaded: dict[str, str]) -> str:
    """Replace PENDING:key with WeChat CDN URLs after upload."""
    out = html_text
    for key, url in uploaded.items():
        out = out.replace(f"{PENDING_PREFIX}{key}", url)
    return out
