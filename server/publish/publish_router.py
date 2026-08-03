"""Publish channel selection (API / browser / auto fallback)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from server.config import get_settings
from server.publish import browser_publisher, wechat_mp


def resolve_publish_mode(mode: str) -> str:
    m = (mode or "auto").strip().lower()
    if m in ("api", "browser", "auto"):
        return m
    return "auto"


async def publish_via_api(
    *,
    title: str,
    author: str,
    digest: str,
    html: str,
    cover_path: Path,
    draft_only: bool = False,
) -> dict[str, Any]:
    thumb_id = await wechat_mp.upload_cover_material(cover_path)
    draft_id = await wechat_mp.create_draft(
        title=title,
        author=author,
        digest=digest,
        html=html,
        thumb_media_id=thumb_id,
    )
    if draft_only:
        return {
            "ok": True,
            "publish_mode": "api",
            "draft_id": draft_id,
            "draft_only": True,
        }
    publish_id = await wechat_mp.submit_publish(draft_id)
    status = await wechat_mp.poll_publish_status(publish_id)
    if int(status.get("publish_status", 0)) != 0:
        return {
            "ok": False,
            "error": f"发布轮询未成功：{status}",
            "draft_id": draft_id,
            "publish_id": publish_id,
        }
    return {
        "ok": True,
        "publish_mode": "api",
        "draft_id": draft_id,
        "publish_id": publish_id,
    }


async def publish_article(
    *,
    run_id: str,
    title: str,
    author: str,
    digest: str,
    html: str,
    cover_path: Path,
    draft_only: bool = False,
) -> dict[str, Any]:
    settings = get_settings()
    mode = resolve_publish_mode(settings.wechat_publish_mode)
    appid = (settings.wechat_appid or "").strip()
    secret = (settings.wechat_appsecret or "").strip()

    if mode == "browser":
        return await browser_publisher.publish_via_browser(
            run_id=run_id,
            title=title,
            author=author,
            digest=digest,
            html=html,
            cover_path=cover_path,
            draft_only=draft_only,
        )

    if mode == "api":
        if not appid or not secret:
            return {
                "ok": False,
                "error": "未配置 WECHAT_APPID / WECHAT_APPSECRET，请在 .env 填写或改用 browser 模式",
            }
        try:
            return await publish_via_api(
                title=title,
                author=author,
                digest=digest,
                html=html,
                cover_path=cover_path,
                draft_only=draft_only,
            )
        except wechat_mp.WeChatMpError as exc:
            return {"ok": False, "error": str(exc), "errcode": exc.errcode}

    # auto
    if appid and secret:
        try:
            return await publish_via_api(
                title=title,
                author=author,
                digest=digest,
                html=html,
                cover_path=cover_path,
                draft_only=draft_only,
            )
        except wechat_mp.WeChatMpError as exc:
            if wechat_mp.should_fallback_to_browser(exc.errcode):
                result = await browser_publisher.publish_via_browser(
                    run_id=run_id,
                    title=title,
                    author=author,
                    digest=digest,
                    html=html,
                    cover_path=cover_path,
                    draft_only=draft_only,
                )
                if result.get("ok"):
                    return result
                return {
                    "ok": False,
                    "error": f"{exc}; 浏览器降级也失败：{result.get('error')}",
                }
            return {"ok": False, "error": str(exc), "errcode": exc.errcode}

    return await browser_publisher.publish_via_browser(
        run_id=run_id,
        title=title,
        author=author,
        digest=digest,
        html=html,
        cover_path=cover_path,
        draft_only=draft_only,
    )
