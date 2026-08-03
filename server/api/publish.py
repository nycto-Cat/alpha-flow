"""WeChat daily commentary publish API."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from server.config import get_settings
from server.publish import browser_publisher, commentary, store
from server.publish.browser_publisher import SHOT_DIR
from server.publish.settings import get_publish_config, save_auto_publish
from server.publish.wechat_login import login_status_payload, start_login_subprocess

router = APIRouter(prefix="/api/publish", tags=["publish"])


class PublishConfigBody(BaseModel):
    auto_publish: bool


def _mask(s: str) -> str:
    s = (s or "").strip()
    if len(s) <= 4:
        return "****" if s else ""
    return s[:2] + "****" + s[-2:]


@router.get("/runs")
async def api_list_runs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    return await store.list_runs(page=page, page_size=page_size)


@router.get("/runs/{run_id}")
async def api_get_run(run_id: str) -> dict[str, Any]:
    row = await store.get_run(run_id)
    if row is None:
        raise HTTPException(404, "记录不存在")
    return store.run_detail(row, include_html=True)


@router.post("/run-now")
async def api_run_now(
    date_str: str | None = Query(None, alias="date"),
    overwrite: int = Query(0, ge=0, le=1),
    publish: int | None = Query(None, ge=0, le=1),
) -> dict[str, Any]:
    pub_date = date.fromisoformat(date_str[:10]) if date_str else date.today()
    existing = await store.get_run_by_date(pub_date)
    if existing and not overwrite:
        raise HTTPException(
            409,
            detail=f"{pub_date.isoformat()} 已有发布记录，请传 overwrite=1 覆盖",
        )
    auto_override: bool | None = None
    if publish is not None:
        auto_override = bool(publish)
    return await commentary.run_pipeline(
        pub_date,
        overwrite=bool(overwrite),
        auto_publish=auto_override,
    )


@router.post("/runs/{run_id}/retry")
async def api_retry_run(run_id: str) -> dict[str, Any]:
    return await commentary.retry_run(run_id)


@router.get("/config")
async def api_publish_config() -> dict[str, Any]:
    settings = get_settings()
    appid = (settings.wechat_appid or "").strip()
    secret = (settings.wechat_appsecret or "").strip()
    mode = (settings.wechat_publish_mode or "auto").strip().lower()
    publish_cfg = await get_publish_config()
    return {
        "wechat_appid_configured": bool(appid),
        "wechat_appid_masked": _mask(appid),
        "wechat_appsecret_configured": bool(secret),
        "publish_mode": mode,
        "browser_session_valid": browser_publisher.session_valid(),
        "ready_api": bool(appid and secret),
        "ready_browser": browser_publisher.session_valid(),
        **publish_cfg,
    }


@router.put("/config")
async def api_put_publish_config(body: PublishConfigBody) -> dict[str, Any]:
    await save_auto_publish(body.auto_publish)
    return await api_publish_config()


@router.get("/config-status")
async def api_config_status() -> dict[str, Any]:
    return await api_publish_config()


@router.post("/wechat-login/start")
async def api_wechat_login_start() -> dict[str, Any]:
    return start_login_subprocess()


@router.get("/wechat-login/status")
async def api_wechat_login_status() -> dict[str, Any]:
    return login_status_payload()


@router.get("/runs/{run_id}/shots")
async def api_list_shots(run_id: str) -> dict[str, Any]:
    paths = browser_publisher.list_shots(run_id)
    return {
        "run_id": run_id,
        "shots": [
            {"name": Path(p).name, "url": f"/api/publish/runs/{run_id}/shots/{Path(p).name}"}
            for p in paths
        ],
    }


@router.get("/runs/{run_id}/shots/{filename}")
async def api_get_shot(run_id: str, filename: str) -> FileResponse:
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(400, "非法文件名")
    path = SHOT_DIR / f"{run_id}_{filename.replace(run_id + '_', '', 1)}"
    if not path.exists():
        # try exact filename
        path = SHOT_DIR / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(404, "截图不存在")
    return FileResponse(path, media_type="image/png", filename=path.name)
