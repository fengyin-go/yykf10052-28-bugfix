"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.certificate import CertificateService
from app.services.channel import ChannelService
from app.services.request import RequestService
from app.services.result import ResultService
from app.services.rotate import RotateService
from app.services.audit import AuditService
from app.services.revoke import RevokeService
from app.services.policy import PolicyService
from app.services.throttle import ThrottleService
from app.services.timestamp import TimestampService
from app.services.batch_sign import BatchSignService
from app.services.chain import ChainService
from app.services.ocsp import OcspService
from app.services.hsm import HsmService
from app.services.backup import BackupService
from app.services.tenant import TenantService
from app.services.alert import AlertService
from app.services.batch import BatchService
from app.services.notarize import NotarizeService
from app.services.limit import LimitService
from app.services.settlement import SettlementService

SERVICES: dict[str, BaseModuleService] = {
    "certificate": CertificateService(),
    "channel": ChannelService(),
    "request": RequestService(),
    "result": ResultService(),
    "rotate": RotateService(),
    "audit": AuditService(),
    "revoke": RevokeService(),
    "policy": PolicyService(),
    "throttle": ThrottleService(),
    "timestamp": TimestampService(),
    "batch_sign": BatchSignService(),
    "chain": ChainService(),
    "ocsp": OcspService(),
    "hsm": HsmService(),
    "backup": BackupService(),
    "tenant": TenantService(),
    "alert": AlertService(),
    "batch": BatchService(),
    "notarize": NotarizeService(),
    "limit": LimitService(),
    "settlement": SettlementService(),
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
