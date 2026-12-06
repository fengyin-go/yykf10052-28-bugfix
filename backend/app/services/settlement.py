"""额度日结领域服务：日结记录由签名受理工作流按同一受理口径写入。

列表/详情仍走通用资源路由，便于工作台与脚本核对每日实际扣额；
业务扣减与幂等核销逻辑在 app.services.signing 中。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class SettlementService(BaseModuleService):
    MODULE = "settlement"
    ENTITY = "额度日结"
    OPERATION_TERM = "日结确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "结算编号",
        "日期",
        "受理标识",
        "请求编号",
        "证书编号",
        "扣减额度",
        "扣减状态",
        "确认时间",
        "备注",
    ]
    REQUIRED_FIELDS = ["结算编号", "日期", "受理标识"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"日结确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
