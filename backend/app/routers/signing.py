"""签名受理工作流接口：受理标识、幂等接办、签名待办、额度日结与证书追溯。

路由在通用资源路由之前注册，保证 ``/api/sign/...``、``/api/settlement/daily``
等两段路径不会被 ``/api/{module}/{entry_id}`` 抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services.signing import workflow

router = APIRouter(tags=["签名受理"])


def _simulate_interrupt(result: dict[str, Any]) -> dict[str, Any]:
    """模拟“登记完成回包中断”：业务已提交，仅让本次响应失败。

    客户端随后用同一受理标识重试，应得到回放回执且额度只扣一次。
    """
    if result.pop("simulate_interrupt", False):
        raise HTTPException(
            status_code=503,
            detail="登记完成回包中断（模拟）：服务端已完成受理与核销，请用同一受理标识重试接办",
        )
    return result


@router.post("/api/sign/accept")
@router.post("/api/sign/register")
@router.post("/api/sign/submit")
@router.post("/api/signing/accept")
@router.post("/api/request/accept")
@router.post("/api/request/register")
def accept_signing(body: dict[str, Any]) -> dict[str, Any]:
    """第一阶段：提交 C7 这类证书的签名登记，取得受理标识（此刻不核销额度）。"""
    return workflow.accept(body)


@router.post("/api/sign/complete")
@router.post("/api/sign/finish")
@router.post("/api/sign/continue")
@router.post("/api/sign/retry")
@router.post("/api/signing/complete")
@router.post("/api/request/complete")
@router.post("/api/request/continue")
@router.post("/api/request/{entry_id}/complete")
def complete_signing(body: dict[str, Any] | None = None, entry_id: int | None = None) -> dict[str, Any]:
    """第二阶段：凭原受理标识接办完成；同一标识重复提交只扣一次额度。"""
    payload = dict(body or {})
    if entry_id is not None and not payload.get("accept_id") and not payload.get("id"):
        payload["id"] = entry_id
    return _simulate_interrupt(workflow.complete(payload))


@router.get("/api/sign/lookup")
@router.get("/api/sign/query")
def lookup_signing(ref: str = Query(..., description="受理标识/请求编号/请求 id")) -> dict[str, Any]:
    """已获第一次受理标识的签名走原业务查回。"""
    return workflow.lookup(ref)


@router.get("/api/sign/accept/{ref}")
@router.get("/api/request/accept/{ref}")
def get_acceptance(ref: str) -> dict[str, Any]:
    result = workflow.lookup(ref)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message", "受理记录不存在"))
    return result


@router.get("/api/sign/todo")
@router.get("/api/sign/pending")
@router.get("/api/request/todo")
def signing_todo(include_done: bool = Query(default=False, description="是否包含已完成项")) -> dict[str, Any]:
    """签名待办：与额度日结共用同一份受理口径；默认只列仍可续办事项。"""
    return workflow.todo(include_done=include_done)


@router.get("/api/sign/settlement")
@router.get("/api/settlement/daily")
def daily_settlement(
    date: str | None = Query(default=None, description="日期 YYYY-MM-DD 前缀"),
    cert: str | None = Query(default=None, description="按证书编号过滤"),
) -> dict[str, Any]:
    """额度日结记录（兼容历史 limit 台账；只统计 signing 日结行的实际扣减）。"""
    return workflow.settlement(date=date, cert=cert)


@router.get("/api/sign/trace")
@router.get("/api/trace")
@router.get("/api/request/trace")
def sign_trace(cert: str = Query(..., description="证书编号，如 C7 / C8")) -> dict[str, Any]:
    """按证书分别解释登记、停用（生效边界）与实际额度扣减。"""
    return workflow.trace(cert)


@router.get("/api/cert-trace/{cert}")
@router.get("/api/cert/{cert}/trace")
def cert_trace_path(cert: str) -> dict[str, Any]:
    return workflow.trace(cert)
