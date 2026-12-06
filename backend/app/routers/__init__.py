"""业务路由汇总：签名受理工作流路由在前，统一资源路由在后按模块 key 分派。"""
from app.routers import resource, signing

# signing 中包含 /api/sign/* 与 /api/request/accept 等两段路径，
# 必须先于 resource 的 /api/{module}/{entry_id} 注册，避免被动态路径吞掉。
ROUTERS = [signing, resource]
