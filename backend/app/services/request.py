"""签名请求领域服务：登记即受理，完成确认时幂等核销额度。

关键修复：异常标记只来自**已经生效（status=已确认）**的证书吊销；
草稿、待确认、已撤回的吊销单一律不得挡住签名登记。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.signing import (
    ACCEPT_BLOCKED,
    QuotaExhaustedError,
    complete_request,
    register_acceptance,
)


class RequestService(BaseModuleService):
    MODULE = "request"
    ENTITY = "签名请求"
    OPERATION_TERM = "请求确认"
    ACTION_HOLD = None
    # 受理/完成会联动吊销边界、额度台账、日结记录与审计，事务内一并提交。
    EXTRA_TX_MODULES = ("revoke", "limit", "settlement", "audit")
    LIST_FIELDS = ["请求编号", "受理标识", "请求摘要", "请求时间", "签名类型", "负责人", "附注"]
    REQUIRED_FIELDS = ["请求编号", "请求摘要", "请求时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"请求确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        # 通用登记入口 = 受理阶段：发受理标识、冻结生效边界、建待核销日结行；
        # 此阶段不扣额度。草稿/待确认吊销不会产生异常标记。
        register_acceptance(entry, source="generic-entry")

    def after_action(self, entry, action):
        if action != "请求确认":
            return None
        if entry.get("受理结论") == ACCEPT_BLOCKED:
            boundary = entry.get("吊销生效边界") or {}
            return (
                f"该请求受理时证书已被 {boundary.get('吊销编号', '已生效吊销')} 停用，"
                "按生效边界不予办理完成；请使用新的有效证书重新登记"
            )
        try:
            receipt = complete_request(entry)
        except QuotaExhaustedError as exc:
            # 余量不足：complete_request 在任何写入前抛出，基类会回滚状态流转。
            return str(exc)
        except Exception as exc:  # 工作流自身的确定性拒绝
            return str(exc)
        entry["completion_receipt"] = {
            key: receipt.get(key)
            for key in (
                "replayed",
                "deducted_this_call",
                "accept_id",
                "quota",
                "message",
            )
        }
        return None
