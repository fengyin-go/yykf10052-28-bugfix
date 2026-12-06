"""证书吊销领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

“吊销确认”是停用的生效边界：确认时盖上生效时间与单调事件序号，
签名受理只承认 status=已确认 的吊销单及其边界位置。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.signing import append_audit, now_text
from app.store import store


class RevokeService(BaseModuleService):
    MODULE = "revoke"
    ENTITY = "吊销"
    OPERATION_TERM = "吊销确认"
    ACTION_HOLD = None
    EXTRA_TX_MODULES = ("audit",)
    LIST_FIELDS = ["吊销编号", "证书编号", "吊销原因", "吊销日期", "负责人", "附注"]
    REQUIRED_FIELDS = ["吊销编号", "证书编号", "吊销原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"吊销确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_action(self, entry, action):
        if action == "吊销确认":
            seq = store.next_seq("event")
            entry["生效状态"] = "已生效"
            entry["生效时间"] = now_text()
            entry["生效序号"] = seq
            entry["abnormal"] = False
            append_audit(
                op_type="证书停用生效",
                detail=(
                    f"吊销单 {entry.get('吊销编号')} 执行吊销确认，证书 "
                    f"{entry.get('证书编号')} 自 {entry['生效时间']} 起生效停用"
                    f"（生效事件序号 {seq}）；此后新签名请求按该边界校验，"
                    "边界前已受理的原标识仍可接办。"
                ),
                ref_no=str(entry.get("吊销编号") or ""),
                operator=str(entry.get("负责人") or "管理员"),
            )
        return None
