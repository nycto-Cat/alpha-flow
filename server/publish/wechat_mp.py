"""WeChat Official Account API channel (authenticated accounts)."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import httpx

from server.config import Settings, get_settings

logger = logging.getLogger(__name__)

_TOKEN_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0}

ERRCODE_MESSAGES = {
    48001: "当前公众号无此接口权限（未认证），请切换浏览器发布模式",
    40164: "本机出口 IP 不在白名单，请到公众号后台更新",
    40001: "AppSecret 错误或 access_token 无效",
    40013: "AppID 无效",
}


class WeChatMpError(Exception):
    def __init__(self, message: str, *, errcode: int | None = None) -> None:
        self.errcode = errcode
        super().__init__(message)


def translate_errcode(errcode: int, fallback: str = "") -> str:
    return ERRCODE_MESSAGES.get(errcode, fallback or f"微信 API 错误 {errcode}")


def should_fallback_to_browser(errcode: int | None) -> bool:
    return errcode in (48001, 40164)


async def get_access_token(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    appid = (settings.wechat_appid or "").strip()
    secret = (settings.wechat_appsecret or "").strip()
    if not appid or not secret:
        raise WeChatMpError("未配置 WECHAT_APPID / WECHAT_APPSECRET")

    now = time.time()
    if _TOKEN_CACHE["token"] and _TOKEN_CACHE["expires_at"] > now + 300:
        return str(_TOKEN_CACHE["token"])

    url = "https://api.weixin.qq.com/cgi-bin/token"
    params = {"grant_type": "client_credential", "appid": appid, "secret": secret}
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, params=params)
        data = resp.json()
    if data.get("errcode"):
        code = int(data["errcode"])
        raise WeChatMpError(translate_errcode(code, data.get("errmsg", "")), errcode=code)
    token = str(data["access_token"])
    expires_in = int(data.get("expires_in") or 7200)
    _TOKEN_CACHE["token"] = token
    _TOKEN_CACHE["expires_at"] = now + expires_in
    return token


async def upload_body_image(png_path: Path, settings: Settings | None = None) -> str:
    """Upload in-article image; returns mmbiz.qpic.cn URL."""
    token = await get_access_token(settings)
    url = f"https://api.weixin.qq.com/cgi-bin/media/uploadimg?access_token={token}"
    async with httpx.AsyncClient(timeout=60) as client:
        with png_path.open("rb") as fh:
            resp = await client.post(url, files={"media": (png_path.name, fh, "image/png")})
        data = resp.json()
    if data.get("errcode"):
        code = int(data["errcode"])
        raise WeChatMpError(translate_errcode(code, data.get("errmsg", "")), errcode=code)
    wx_url = str(data.get("url") or "")
    if "mmbiz.qpic.cn" not in wx_url:
        raise WeChatMpError(f"uploadimg 返回异常 URL：{wx_url}")
    return wx_url


async def upload_cover_material(png_path: Path, settings: Settings | None = None) -> str:
    """Upload permanent cover material; returns thumb_media_id."""
    token = await get_access_token(settings)
    url = f"https://api.weixin.qq.com/cgi-bin/material/add_material?access_token={token}&type=image"
    async with httpx.AsyncClient(timeout=60) as client:
        with png_path.open("rb") as fh:
            resp = await client.post(url, files={"media": (png_path.name, fh, "image/png")})
        data = resp.json()
    if data.get("errcode"):
        code = int(data["errcode"])
        raise WeChatMpError(translate_errcode(code, data.get("errmsg", "")), errcode=code)
    media_id = str(data.get("media_id") or "")
    if not media_id:
        raise WeChatMpError("add_material 未返回 media_id")
    return media_id


async def create_draft(
    *,
    title: str,
    author: str,
    digest: str,
    html: str,
    thumb_media_id: str,
    settings: Settings | None = None,
) -> str:
    token = await get_access_token(settings)
    url = f"https://api.weixin.qq.com/cgi-bin/draft/add?access_token={token}"
    payload = {
        "articles": [
            {
                "title": title,
                "author": author,
                "digest": digest,
                "content": html,
                "thumb_media_id": thumb_media_id,
                "need_open_comment": 0,
                "only_fans_can_comment": 0,
            }
        ]
    }
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, json=payload)
        data = resp.json()
    if data.get("errcode"):
        code = int(data["errcode"])
        raise WeChatMpError(translate_errcode(code, data.get("errmsg", "")), errcode=code)
    draft_id = str(data.get("media_id") or "")
    if not draft_id:
        raise WeChatMpError("draft/add 未返回 media_id")
    return draft_id


async def submit_publish(draft_id: str, settings: Settings | None = None) -> str:
    token = await get_access_token(settings)
    url = f"https://api.weixin.qq.com/cgi-bin/freepublish/submit?access_token={token}"
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, json={"media_id": draft_id})
        data = resp.json()
    if data.get("errcode"):
        code = int(data["errcode"])
        raise WeChatMpError(translate_errcode(code, data.get("errmsg", "")), errcode=code)
    publish_id = str(data.get("publish_id") or "")
    if not publish_id:
        raise WeChatMpError("freepublish/submit 未返回 publish_id")
    return publish_id


async def get_publish_status(publish_id: str, settings: Settings | None = None) -> dict[str, Any]:
    token = await get_access_token(settings)
    url = f"https://api.weixin.qq.com/cgi-bin/freepublish/get?access_token={token}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(url, json={"publish_id": publish_id})
        return resp.json()


async def poll_publish_status(
    publish_id: str,
    *,
    settings: Settings | None = None,
    attempts: int = 3,
    interval_s: float = 5.0,
) -> dict[str, Any]:
    import asyncio

    last: dict[str, Any] = {}
    for _ in range(attempts):
        last = await get_publish_status(publish_id, settings=settings)
        if int(last.get("publish_status", 0)) == 0:
            return last
        await asyncio.sleep(interval_s)
    return last
