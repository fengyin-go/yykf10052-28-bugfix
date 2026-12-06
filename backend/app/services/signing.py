"""签名受理工作流：以“吊销生效边界”为唯一受理判据。

业务口径（额度日结与签名待办共用同一份受理记录）：

1. 签名登记进入受理阶段时生成稳定的 ``受理标识``，同时冻结当时的吊销生效边界
   快照；此阶段只登记受理与待核销日结行，**不扣减额度**。
2. 吊销单只有状态为 ``已确认`` 才是“已经生效的停用”；``草稿``、``待确认``、
   ``已撤回`` 都不能拦截签名受理。
3. 受理资格按事件序号逐次判定：受理事件序号早于该证书最近一次吊销生效序号的，
   原受理资格有效，可凭原受理标识继续办理完成；受理晚于生效边界的新请求一律
   按实际生效吊销拦截。
4. 完成（登记终包/请求确认）按受理标识幂等核销一次日额度并把同一条日结记录
   置为 ``已扣额``；回包中断后用同一标识重试只回放回执，绝不重复扣额。
5. 历史额度记录（含非数值的示例余量）保持兼容：扣减只作用于可解析为数值的
   日剩余量台账，旧记录原样保留并可在追溯中核对。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.store import store

REQUEST_MODULE = "request"
REVOKE_MODULE = "revoke"
LIMIT_MODULE = "limit"
SETTLE_MODULE = "settlement"
AUDIT_MODULE = "audit"

EFFECTIVE_STATUS = "已确认"

ACCEPT_PASSED = "受理通过"
ACCEPT_BLOCKED = "已停用拦截"
COMPLETE_PENDING = "待完成"
COMPLETE_DONE = "已完成"

WRITE_OFF_PENDING = "待核销"
WRITE_OFF_DONE = "已扣额"

QUOTA_AMOUNT = 1


class QuotaExhaustedError(Exception):
    """日额度不足，完成办理被拒绝（调用方应保证此前没有任何扣减写入）。"""


class AcceptanceNotFoundError(Exception):
    """受理标识无法查回到任何签名请求。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def compact_date() -> str:
    return datetime.now().strftime("%Y%m%d")


def cert_no_of(row: dict[str, Any]) -> str:
    """签名请求与吊销单之间的证书关联键。

    通用工作台里签名请求用 ``签名类型`` 承载证书编号（与历史校验逻辑一致），
    新受理接口也允许显式传 ``证书编号``。
    """
    return str(row.get("证书编号") or row.get("签名类型") or "").strip()


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on", "是", "模拟")


def pick(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按候选键名取值，兼容 camelCase / 中文别名。"""
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    lowered = {str(k).casefold(): v for k, v in data.items()}
    for key in keys:
        hit = lowered.get(key.casefold())
        if hit not in (None, ""):
            return hit
    return default


def next_row_id(module: str) -> int:
    return max((int(row.get("id", 0)) for row in store.rows(module)), default=0) + 1


def _event_seq() -> int:
    return store.next_seq("event")


def make_accept_id(seq: int) -> str:
    return f"SL-{compact_date()}-{seq:04d}"


def make_settlement_no(seq: int) -> str:
    return f"JS-{compact_date()}-{seq:04d}"


def make_audit_no(seq: int) -> str:
    return f"AUD-LOG-{seq:05d}"


# ---------------------------------------------------------------------------
# 吊销生效边界
# ---------------------------------------------------------------------------

def effective_revocations(cert: str) -> list[dict[str, Any]]:
    """返回某证书当前所有已生效吊销单，按生效位置（事件序号/id）升序。"""
    if not cert:
        return []
    rows = [
        row for row in store.rows(REVOKE_MODULE)
        if str(row.get("证书编号", "")).strip() == cert
        and row.get("status") == EFFECTIVE_STATUS
    ]
    rows.sort(key=lambda r: (int(r.get("生效序号") or 0), int(r.get("id") or 0)))
    return rows


def effective_boundary(cert: str) -> dict[str, Any] | None:
    """该证书最近一次生效停用的边界快照；没有已确认吊销时为 None。"""
    rows = effective_revocations(cert)
    if not rows:
        return None
    row = rows[-1]
    return {
        "effective": True,
        "revoke_id": row.get("id"),
        "吊销编号": row.get("吊销编号"),
        "证书编号": cert,
        "effective_at": row.get("生效时间") or str(row.get("吊销日期") or ""),
        "effective_seq": row.get("生效序号"),
        "revoke_status": row.get("status"),
    }


def eligibility_vs_boundary(accepted_seq: Any, boundary: dict[str, Any] | None) -> dict[str, Any]:
    """按停用生效位置逐次核对一条受理的资格。"""
    if boundary is None:
        return {
            "eligible": True,
            "rule": "吊销单尚未生效（草稿/待确认/已撤回均不算生效）",
            "position": "无生效边界",
        }
    eff_seq = boundary.get("effective_seq")
    try:
        acc = int(accepted_seq) if accepted_seq not in (None, "") else None
        eff = int(eff_seq) if eff_seq not in (None, "") else None
    except (TypeError, ValueError):
        acc = eff = None
    if acc is not None and eff is not None:
        if acc < eff:
            return {
                "eligible": True,
                "rule": "受理事件早于吊销生效边界，原受理资格冻结有效，可凭原标识接办",
                "position": f"受理序号 {acc} < 生效序号 {eff}",
            }
        if acc == eff:
            return {
                "eligible": True,
                "rule": "受理与停用生效同序号边界，按受理在先口径保留资格",
                "position": f"受理序号 {acc} == 生效序号 {eff}",
            }
        return {
            "eligible": False,
            "rule": "受理事件晚于吊销生效边界，属于已停用证书上的新请求，不予受理/续办",
            "position": f"受理序号 {acc} > 生效序号 {eff}",
        }
    # 历史数据没有事件序号：以状态与时间文本做保守判定。
    return {
        "eligible": False,
        "rule": "缺少受理/生效序号，无法证明受理早于生效，按已生效停用拦截",
        "position": "序号缺失",
    }


# ---------------------------------------------------------------------------
# 审计与日结台账
# ---------------------------------------------------------------------------

def append_audit(*, op_type: str, detail: str, ref_no: str = "", operator: str = "签名组") -> dict[str, Any]:
    rows = store.rows(AUDIT_MODULE)
    seq = _event_seq()
    row = {
        "id": next_row_id(AUDIT_MODULE),
        "status": EFFECTIVE_STATUS,
        "pending": False,
        "abnormal": False,
        "审计编号": make_audit_no(seq),
        "操作时间": now_text(),
        "操作类型": op_type,
        "操作详情": detail,
        "负责人": operator,
        "附注": ref_no,
        "来源": "signing-workflow",
    }
    rows.append(row)
    return row


def find_settlement(accept_id: str) -> dict[str, Any] | None:
    for row in store.rows(SETTLE_MODULE):
        if str(row.get("受理标识") or "") == str(accept_id):
            return row
    return None


def create_pending_settlement(
    *, accept_id: str, request_no: str, cert: str, amount: int = QUOTA_AMOUNT
) -> dict[str, Any]:
    """受理时写一条“待核销”日结行；不改动额度余量。"""
    existing = find_settlement(accept_id)
    if existing is not None:
        return existing
    seq = _event_seq()
    row = {
        "id": next_row_id(SETTLE_MODULE),
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "结算编号": make_settlement_no(seq),
        "日期": today_text(),
        "受理标识": accept_id,
        "请求编号": request_no,
        "证书编号": cert,
        "扣减额度": amount,
        "扣减前余量": None,
        "扣减后余量": None,
        "扣减状态": WRITE_OFF_PENDING,
        "确认时间": "",
        "来源": "signing-workflow",
        "备注": "受理已取得标识，额度尚未核销",
    }
    store.rows(SETTLE_MODULE).append(row)
    return row


def numeric_daily_limits() -> list[tuple[dict[str, Any], int]]:
    """可参与日结扣减的额度台账；非数值的历史示例记录被跳过但原样保留。"""
    result: list[tuple[dict[str, Any], int]] = []
    for row in store.rows(LIMIT_MODULE):
        raw = row.get("日剩余量")
        try:
            remaining = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        result.append((row, remaining))
    result.sort(key=lambda item: int(item[0].get("id", 0)))
    return result


def deduct_daily_quota(amount: int = QUOTA_AMOUNT) -> dict[str, Any] | None:
    """在当前事务内幂等无关地扣减一次日额度；调用方保证每个受理只调用一次。

    没有任何数值型额度台账时返回 None（日结仍记录“无额度台账”，不伪造扣减）。
    余量不足时抛 QuotaExhaustedError，且不修改任何行。
    """
    candidates = numeric_daily_limits()
    if not candidates:
        return None
    row, remaining = candidates[0]
    if remaining < amount:
        raise QuotaExhaustedError(
            f"日额度不足：{row.get('额度编号')} 日剩余量 {remaining} < 需扣减 {amount}"
        )
    before = remaining
    after = remaining - amount
    row["日剩余量"] = str(after)
    return {
        "额度模块id": row.get("id"),
        "额度编号": row.get("额度编号"),
        "扣减前余量": before,
        "扣减后余量": after,
        "扣减额度": amount,
    }


# ---------------------------------------------------------------------------
# 受理登记（两阶段之第一阶段）
# ---------------------------------------------------------------------------

def register_acceptance(
    entry: dict[str, Any],
    *,
    source: str = "generic-entry",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """在一条已 append 到 request 列表的新请求上落地受理口径。

    就地补全受理标识、边界快照与受理结论；返回受理结果摘要。
    """
    cert = cert_no_of(entry)
    seq = _event_seq()
    accept_id = str(entry.get("受理标识") or make_accept_id(seq))
    entry["受理标识"] = accept_id
    entry["受理序号"] = int(entry.get("受理序号") or seq)
    entry["受理时间"] = entry.get("受理时间") or now_text()
    entry["证书编号"] = cert
    entry["受理来源"] = source
    if idempotency_key:
        entry["幂等键"] = str(idempotency_key)

    boundary = effective_boundary(cert)
    entry["吊销生效边界"] = boundary
    eligibility = eligibility_vs_boundary(entry["受理序号"], boundary)
    entry["受理资格核对"] = eligibility

    if boundary is not None or not eligibility["eligible"]:
        # 已经生效的停用必须在新签名请求中反映：异常标记只来自已生效吊销，
        # 并明确回执所依据的是哪一张实际生效的吊销单。
        revoke_no = (boundary or {}).get("吊销编号", "")
        effective_at = (boundary or {}).get("effective_at", "")
        entry["abnormal"] = True
        entry["blocked"] = True
        entry["受理结论"] = ACCEPT_BLOCKED
        entry["完成状态"] = "不予受理"
        entry["扣额状态"] = "不扣额"
        entry["附注"] = (
            f"证书已吊销：{revoke_no} 已于 {effective_at} 生效，"
            f"新签名请求按生效边界不予受理（受理标识 {accept_id}）"
        )
        append_audit(
            op_type="签名受理拦截",
            detail=(
                f"证书 {cert} 存在已生效吊销 {revoke_no}（生效序号 "
                f"{(boundary or {}).get('effective_seq')}）；受理 {accept_id} "
                f"序号 {entry['受理序号']}，{eligibility['position']}，拦截登记。"
            ),
            ref_no=accept_id,
        )
        return {
            "ok": False,
            "accepted": False,
            "accept_id": accept_id,
            "cert": cert,
            "boundary": boundary,
            "eligibility": eligibility,
            "message": entry["附注"],
        }

    entry["abnormal"] = False
    entry["blocked"] = False
    entry["受理结论"] = ACCEPT_PASSED
    entry["完成状态"] = COMPLETE_PENDING
    entry["扣额状态"] = WRITE_OFF_PENDING
    if not str(entry.get("附注") or "").strip() or str(entry.get("附注")).endswith("样例"):
        entry["附注"] = f"已受理（{accept_id}），等待登记完成并核销日额度"
    create_pending_settlement(
        accept_id=accept_id,
        request_no=str(entry.get("请求编号") or ""),
        cert=cert,
    )
    append_audit(
        op_type="签名受理登记",
        detail=(
            f"签名请求 {entry.get('请求编号')} 取得受理标识 {accept_id}（序号 "
            f"{entry['受理序号']}）；证书 {cert} 无已生效吊销，草稿/待确认吊销不拦截；"
            "额度尚未核销。"
        ),
        ref_no=accept_id,
    )
    return {
        "ok": True,
        "accepted": True,
        "accept_id": accept_id,
        "cert": cert,
        "boundary": None,
        "eligibility": eligibility,
        "message": f"签名申请已受理，受理标识 {accept_id}，额度尚未核销",
    }


# ---------------------------------------------------------------------------
# 完成接办（两阶段之第二阶段，幂等核销）
# ---------------------------------------------------------------------------

def resolve_request(ref: Any) -> dict[str, Any] | None:
    """按受理标识 / 请求 id / 请求编号 / 幂等键查回原业务请求。"""
    if ref is None:
        return None
    text = str(ref).strip()
    if not text:
        return None
    rows = store.rows(REQUEST_MODULE)
    for row in rows:
        if str(row.get("受理标识") or "") == text:
            return row
    if text.isdigit():
        row = store.find(REQUEST_MODULE, int(text))
        if row is not None:
            return row
    for row in rows:
        if str(row.get("请求编号") or "") == text:
            return row
    for row in rows:
        if str(row.get("幂等键") or "") == text:
            return row
    # 兼容直接传“SL 编号”之外的回执片段
    for row in rows:
        if text in str(row.get("受理标识") or ""):
            return row
    return None


def _is_completed(entry: dict[str, Any], ledger: dict[str, Any] | None) -> bool:
    return (
        entry.get("完成状态") == COMPLETE_DONE
        or entry.get("扣额状态") == WRITE_OFF_DONE
        or (ledger is not None and ledger.get("扣减状态") == WRITE_OFF_DONE)
    )


def complete_request(
    entry: dict[str, Any],
    *,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """凭原受理标识完成登记：首次核销一次额度并落日结；重复调用回放同一回执。

    必须在包含 request/limit/settlement/audit 的事务内调用。
    """
    accept_id = str(entry.get("受理标识") or "").strip()
    if not accept_id:
        # 兼容历史请求：没有受理标识时以请求编号/id 补一个，保证旧业务也能查回。
        accept_id = f"LEGACY-{entry.get('id') or entry.get('请求编号')}"
        entry["受理标识"] = accept_id
        entry.setdefault("受理序号", _event_seq())
        entry.setdefault("受理时间", now_text())
        entry.setdefault("证书编号", cert_no_of(entry))
        if entry.get("受理结论") is None:
            entry["受理结论"] = ACCEPT_PASSED
            entry["完成状态"] = COMPLETE_PENDING
            entry["扣额状态"] = WRITE_OFF_PENDING
            create_pending_settlement(
                accept_id=accept_id,
                request_no=str(entry.get("请求编号") or ""),
                cert=cert_no_of(entry),
            )

    cert = cert_no_of(entry)
    ledger = find_settlement(accept_id)

    # 拦截类受理（受理时已生效停用）不允许借完成环节绕过边界。
    if entry.get("受理结论") == ACCEPT_BLOCKED:
        boundary = entry.get("吊销生效边界") or effective_boundary(cert)
        raise AcceptanceNotFoundError(
            f"受理标识 {accept_id} 在受理时即因证书 {cert} 被"
            f" {(boundary or {}).get('吊销编号', '已生效吊销')} 停用而拦截，"
            "不存在可续办的登记完成"
        )

    if _is_completed(entry, ledger):
        quota_info = None
        if ledger and ledger.get("扣减后余量") is not None:
            quota_info = {
                "额度编号": ledger.get("额度编号") or "",
                "扣减前余量": ledger.get("扣减前余量"),
                "扣减后余量": ledger.get("扣减后余量"),
                "扣减额度": ledger.get("扣减额度", QUOTA_AMOUNT),
            }
        return {
            "ok": True,
            "replayed": True,
            "deducted_this_call": False,
            "accept_id": accept_id,
            "request_id": entry.get("id"),
            "请求编号": entry.get("请求编号"),
            "cert": cert,
            "status": entry.get("status"),
            "完成状态": COMPLETE_DONE,
            "扣额状态": WRITE_OFF_DONE,
            "quota": quota_info,
            "settlement": ledger,
            "message": "同一受理标识重复提交：原登记已完成，额度只扣一次，回放原回执",
        }

    amount = int(entry.get("扣减额度") or QUOTA_AMOUNT)
    quota_info = deduct_daily_quota(amount)  # 余量不足在此抛错，此前无任何写入
    seq = _event_seq()
    finished_at = now_text()

    entry["status"] = "已确认"
    entry["pending"] = False
    entry["abnormal"] = False
    entry["完成状态"] = COMPLETE_DONE
    entry["扣额状态"] = WRITE_OFF_DONE
    entry["完成时间"] = finished_at
    entry["完成序号"] = seq
    if idempotency_key:
        entry["完成幂等键"] = str(idempotency_key)

    if ledger is None:
        ledger = create_pending_settlement(
            accept_id=accept_id,
            request_no=str(entry.get("请求编号") or ""),
            cert=cert,
            amount=amount,
        )
    ledger["status"] = "已确认"
    ledger["pending"] = False
    ledger["扣减状态"] = WRITE_OFF_DONE
    ledger["确认时间"] = finished_at
    ledger["日期"] = ledger.get("日期") or today_text()
    ledger["扣减额度"] = amount
    if quota_info is not None:
        ledger["扣减前余量"] = quota_info["扣减前余量"]
        ledger["扣减后余量"] = quota_info["扣减后余量"]
        ledger["额度编号"] = quota_info["额度编号"]
    else:
        ledger["备注"] = "无数值型额度台账，日结记录实际扣减为 0（历史非数值记录兼容保留）"

    boundary_now = effective_boundary(cert)
    eligibility = eligibility_vs_boundary(entry.get("受理序号"), entry.get("吊销生效边界") or boundary_now)
    entry["完成时边界核对"] = eligibility

    append_audit(
        op_type="签名完成与额度核销",
        detail=(
            f"受理标识 {accept_id}（请求 {entry.get('请求编号')}，证书 {cert}）完成登记；"
            f"幂等核销额度 {amount}，"
            + (f"余量 {quota_info['扣减前余量']}→{quota_info['扣减后余量']}（{quota_info['额度编号']}）；"
               if quota_info else "未发现数值额度台账；")
            + f"受理资格口径：{eligibility['rule']}。"
        ),
        ref_no=accept_id,
        operator=str(entry.get("负责人") or "签名组"),
    )

    return {
        "ok": True,
        "replayed": False,
        "deducted_this_call": True,
        "accept_id": accept_id,
        "request_id": entry.get("id"),
        "请求编号": entry.get("请求编号"),
        "cert": cert,
        "status": "已确认",
        "完成状态": COMPLETE_DONE,
        "扣额状态": WRITE_OFF_DONE,
        "quota": quota_info,
        "settlement": ledger,
        "boundary_now": boundary_now,
        "eligibility": eligibility,
        "message": (
            f"登记完成：受理标识 {accept_id} 已接办，额度核销 {amount} 次；"
            "同一标识重复提交只回放回执、不再扣额度"
        ),
    }


# ---------------------------------------------------------------------------
# 查询：签名待办 / 额度日结 / 证书追溯
# ---------------------------------------------------------------------------

def todo_items(include_done: bool = False) -> list[dict[str, Any]]:
    """签名待办：与日结共用受理记录。

    默认只返回“受理通过、尚未完成且按生效边界仍有续办资格”的事项；
    include_done=True 时连同已完成项一起返回（带 已完成/可续办 标记）。
    """
    items: list[dict[str, Any]] = []
    for entry in store.rows(REQUEST_MODULE):
        if entry.get("受理结论") != ACCEPT_PASSED:
            continue
        done = entry.get("完成状态") == COMPLETE_DONE or entry.get("扣额状态") == WRITE_OFF_DONE
        boundary = entry.get("吊销生效边界")
        eligibility = eligibility_vs_boundary(entry.get("受理序号"), boundary)
        item = {
            "id": entry.get("id"),
            "受理标识": entry.get("受理标识"),
            "请求编号": entry.get("请求编号"),
            "证书编号": cert_no_of(entry),
            "请求摘要": entry.get("请求摘要"),
            "负责人": entry.get("负责人"),
            "受理时间": entry.get("受理时间"),
            "受理序号": entry.get("受理序号"),
            "完成状态": entry.get("完成状态") or COMPLETE_PENDING,
            "扣额状态": entry.get("扣额状态") or WRITE_OFF_PENDING,
            "可续办": (not done) and eligibility["eligible"],
            "已完成": done,
            "受理资格核对": eligibility,
            "当前生效边界": effective_boundary(cert_no_of(entry)),
        }
        items.append(item)
    items.sort(key=lambda x: int(x.get("受理序号") or x.get("id") or 0))
    if not include_done:
        items = [item for item in items if item["可续办"]]
    return items


def settlement_rows(date: str | None = None, cert: str | None = None) -> list[dict[str, Any]]:
    rows = list(store.rows(SETTLE_MODULE))
    if date:
        rows = [r for r in rows if str(r.get("日期") or "").startswith(date.strip())]
    if cert:
        rows = [r for r in rows if str(r.get("证书编号") or "").strip() == cert.strip()]
    rows.sort(key=lambda r: int(r.get("id") or 0))
    return rows


def trace_certificate(cert: str) -> dict[str, Any]:
    """把一张证书的登记、停用、实际额度扣减分成三段解释，C7/C8 均可独立核对。"""
    cert = str(cert or "").strip()
    boundary_now = effective_boundary(cert)

    revocations = []
    for row in store.rows(REVOKE_MODULE):
        if str(row.get("证书编号", "")).strip() != cert:
            continue
        boundary_like = {
            "revoke_id": row.get("id"),
            "吊销编号": row.get("吊销编号"),
            "status": row.get("status"),
            "吊销原因": row.get("吊销原因"),
            "吊销日期": row.get("吊销日期"),
            "生效时间": row.get("生效时间"),
            "生效序号": row.get("生效序号"),
            "是否已生效": row.get("status") == EFFECTIVE_STATUS,
        }
        revocations.append(boundary_like)
    revocations.sort(key=lambda r: (int(r.get("生效序号") or 0), int(r.get("revoke_id") or 0)))

    registrations = []
    for row in store.rows(REQUEST_MODULE):
        if cert_no_of(row) != cert:
            continue
        snapshot_boundary = row.get("吊销生效边界")
        accept_snapshot = row.get("受理资格核对") or eligibility_vs_boundary(
            row.get("受理序号"), snapshot_boundary
        )
        # 追溯核对：把每条受理的事件位置与该证书“当前最近生效边界”逐次比较，
        # 得到可用于对账的资格结论；受理当时的冻结口径同时保留。
        reconciled = eligibility_vs_boundary(row.get("受理序号"), boundary_now)
        registrations.append({
            "request_id": row.get("id"),
            "请求编号": row.get("请求编号"),
            "受理标识": row.get("受理标识"),
            "请求摘要": row.get("请求摘要"),
            "请求时间": row.get("请求时间"),
            "登记状态": row.get("status"),
            "abnormal": bool(row.get("abnormal")),
            "受理结论": row.get("受理结论"),
            "受理时间": row.get("受理时间"),
            "受理序号": row.get("受理序号"),
            "完成状态": row.get("完成状态"),
            "扣额状态": row.get("扣额状态"),
            "完成时间": row.get("完成时间"),
            "受理时边界": snapshot_boundary,
            "受理时资格核对": accept_snapshot,
            "受理资格核对": reconciled,
            "当前生效边界": boundary_now,
            "附注": row.get("附注"),
        })
    registrations.sort(key=lambda r: int(r.get("受理序号") or r.get("request_id") or 0))

    deductions = []
    total_deducted = 0
    pending_amount = 0
    for ledger in store.rows(SETTLE_MODULE):
        if str(ledger.get("证书编号") or "").strip() != cert:
            continue
        amount = int(ledger.get("扣减额度") or 0)
        if ledger.get("扣减状态") == WRITE_OFF_DONE:
            total_deducted += amount
        elif ledger.get("扣减状态") == WRITE_OFF_PENDING:
            pending_amount += amount
        deductions.append({
            "结算编号": ledger.get("结算编号"),
            "日期": ledger.get("日期"),
            "受理标识": ledger.get("受理标识"),
            "请求编号": ledger.get("请求编号"),
            "扣减额度": amount,
            "扣减状态": ledger.get("扣减状态"),
            "扣减前余量": ledger.get("扣减前余量"),
            "扣减后余量": ledger.get("扣减后余量"),
            "额度编号": ledger.get("额度编号"),
            "确认时间": ledger.get("确认时间"),
            "备注": ledger.get("备注"),
        })
    deductions.sort(key=lambda r: str(r.get("确认时间") or r.get("日期") or ""))

    quota_state = [
        {"额度编号": row.get("额度编号"), "日剩余量": row.get("日剩余量")}
        for row in store.rows(LIMIT_MODULE)
    ]

    eligible_continue = [
        r["受理标识"] for r in registrations
        if r.get("受理结论") == ACCEPT_PASSED
        and r.get("完成状态") != COMPLETE_DONE
        and (r.get("受理资格核对") or {}).get("eligible")
    ]

    lines = {
        "登记": (
            f"证书 {cert} 共有 {len(registrations)} 条签名登记/受理记录："
            + ("；".join(
                f"{r.get('受理标识') or r.get('请求编号')}（{r.get('受理结论') or r.get('登记状态')}，"
                f"完成={r.get('完成状态') or '—'}，扣额={r.get('扣额状态') or '—'}，"
                f"资格核对：{('有效，' if (r.get('受理资格核对') or {}).get('eligible') else '无效，')}"
                f"{(r.get('受理资格核对') or {}).get('position', '')}）"
                for r in registrations
            ) or "无登记记录")
        ),
        "停用": (
            f"证书 {cert} 共有 {len(revocations)} 张吊销单："
            + ("；".join(
                f"{r.get('吊销编号')} 状态={r.get('status')}"
                + (f"，已生效停用，生效时间={r.get('生效时间')}，生效序号={r.get('生效序号')}"
                   if r.get("是否已生效") else "（草稿/待确认/已撤回，未生效，不拦截签名）")
                for r in revocations
            ) or "无吊销单，证书未被停用")
            + (f"；当前实际生效边界：{boundary_now['吊销编号']} @ {boundary_now['effective_at']}"
               if boundary_now else "；当前无生效停用边界（草稿和待确认吊销不算生效）")
        ),
        "扣减": (
            f"证书 {cert} 关联日结 {len(deductions)} 条：已实际扣额 {total_deducted} 额度，"
            f"待核销 {pending_amount}；"
            + ("；".join(
                f"{d.get('结算编号')}/{d.get('受理标识')} {d.get('扣减状态')} "
                f"{d.get('扣减前余量')}→{d.get('扣减后余量')}"
                for d in deductions
            ) or "无额度扣减记录")
        ),
    }

    return {
        "cert": cert,
        "effective_boundary": boundary_now,
        "revocations": revocations,
        "registrations": registrations,
        "deductions": deductions,
        "quota_state": quota_state,
        "summary": {
            "吊销单数": len(revocations),
            "已生效吊销数": sum(1 for r in revocations if r["是否已生效"]),
            "登记数": len(registrations),
            "受理通过数": sum(1 for r in registrations if r.get("受理结论") == ACCEPT_PASSED),
            "拦截数": sum(1 for r in registrations if r.get("受理结论") == ACCEPT_BLOCKED),
            "已完成登记数": sum(1 for r in registrations if r.get("完成状态") == COMPLETE_DONE),
            "实际扣减额度": total_deducted,
            "待核销额度": pending_amount,
            "仍可续办受理标识": eligible_continue,
        },
        "explanation": lines,
    }


# request 模块的登记字段（与 RequestService.LIST_FIELDS 保持一致）。
REQUEST_LIST_FIELDS = ["请求编号", "受理标识", "请求摘要", "请求时间", "签名类型", "负责人", "附注"]
REQUEST_REQUIRED_FIELDS = ["请求编号", "请求摘要", "请求时间"]

WORKFLOW_MODULES = (
    REQUEST_MODULE,
    REVOKE_MODULE,
    LIMIT_MODULE,
    SETTLE_MODULE,
    AUDIT_MODULE,
)


class SigningWorkflow:
    """路由层门面：归一化入参别名、划定事务边界，业务规则全部在本模块函数中。"""

    # -- 第一阶段：受理 -----------------------------------------------------

    def accept(self, body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        values = body.get("values")
        data: dict[str, Any] = dict(values) if isinstance(values, dict) else {}
        for key, value in body.items():
            if key == "values":
                continue
            if value not in (None, ""):
                data[key] = value

        idem = pick(data, "idempotency_key", "idempotencyKey", "幂等键", "client_token", "token")

        with store.transaction(*WORKFLOW_MODULES):
            if idem:
                replay = next(
                    (r for r in store.rows(REQUEST_MODULE)
                     if str(r.get("幂等键") or "") == str(idem)),
                    None,
                )
                if replay is not None:
                    return self._accept_payload(replay, replayed=True)

            request_no = pick(data, "请求编号", "request_no", "requestNo", "biz_no")
            summary = pick(data, "请求摘要", "summary", "摘要")
            req_time = pick(data, "请求时间", "request_time", "req_time", "time") or today_text()
            cert = pick(
                data, "证书编号", "cert_no", "certNo", "certificate_no",
                "cert", "签名类型",
            )
            owner = pick(data, "负责人", "owner", "operator")
            note = pick(data, "附注", "remark", "note")

            required_missing = [
                field for field, value in (
                    ("请求编号", request_no),
                    ("请求摘要", summary),
                    ("请求时间", req_time),
                ) if not str(value or "").strip()
            ]
            if required_missing or not str(cert or "").strip():
                missing_all = required_missing + (["证书编号/签名类型"] if not str(cert or "").strip() else [])
                return {"ok": False, "message": f"缺少必填字段：{'、'.join(missing_all)}"}

            entry: dict[str, Any] = {"id": next_row_id(REQUEST_MODULE)}
            entry.update({field: None for field in REQUEST_LIST_FIELDS})
            entry["请求编号"] = str(request_no)
            entry["请求摘要"] = str(summary)
            entry["请求时间"] = str(req_time)
            # 证书关联键同时写入“签名类型”（工作台列）与“证书编号”（工作流口径）。
            entry["签名类型"] = str(cert)
            entry["证书编号"] = str(cert)
            if owner is not None:
                entry["负责人"] = str(owner)
            if note is not None:
                entry["附注"] = str(note)
            entry["status"] = "草稿"
            entry["pending"] = True
            entry["abnormal"] = False
            store.rows(REQUEST_MODULE).append(entry)

            result = register_acceptance(entry, source="sign-api", idempotency_key=idem)
            return self._accept_payload(entry, replayed=False, register_result=result)

    @staticmethod
    def _accept_payload(
        entry: dict[str, Any],
        *,
        replayed: bool,
        register_result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        blocked = entry.get("受理结论") == ACCEPT_BLOCKED
        message = (register_result or {}).get("message") or (
            "签名申请已受理，受理标识 " + str(entry.get("受理标识"))
            if not blocked else str(entry.get("附注") or "证书已生效停用，不予受理")
        )
        return {
            "ok": not blocked,
            "accepted": not blocked,
            "replayed": replayed,
            "message": message,
            "accept_id": entry.get("受理标识"),
            "受理标识": entry.get("受理标识"),
            "request_id": entry.get("id"),
            "请求编号": entry.get("请求编号"),
            "cert": cert_no_of(entry),
            "boundary": entry.get("吊销生效边界"),
            "eligibility": entry.get("受理资格核对"),
            "entry": entry,
        }

    # -- 第二阶段：完成/接办（幂等）----------------------------------------

    def complete(self, body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        ref = pick(
            body,
            "accept_id", "acceptId", "accept_no", "acceptNo", "受理标识",
            "request_id", "requestId", "id", "请求编号", "ref", "token",
        )
        idem = pick(body, "idempotency_key", "idempotencyKey", "幂等键", "client_token")
        simulate = _as_bool(pick(
            body, "simulate_interrupt", "simulateInterrupt", "interrupt",
            "drop_response", "fault_injection",
        ))
        if ref in (None, ""):
            return {"ok": False, "message": "缺少受理标识（accept_id/受理标识/请求编号）",
                    "simulate_interrupt": simulate}

        with store.transaction(*WORKFLOW_MODULES):
            entry = resolve_request(ref)
            if entry is None:
                return {
                    "ok": False,
                    "message": f"查无受理标识对应的签名请求：{ref}",
                    "simulate_interrupt": simulate,
                }
            try:
                receipt = complete_request(entry, idempotency_key=idem)
            except (QuotaExhaustedError, AcceptanceNotFoundError) as exc:
                return {
                    "ok": False,
                    "message": str(exc),
                    "accept_id": entry.get("受理标识"),
                    "entry": entry,
                    "simulate_interrupt": simulate,
                }
            receipt["simulate_interrupt"] = simulate
            return receipt

    # -- 查询 ---------------------------------------------------------------

    def lookup(self, ref: str) -> dict[str, Any]:
        entry = resolve_request(ref)
        if entry is None:
            return {"ok": False, "message": f"查无受理标识对应的签名请求：{ref}"}
        ledger = find_settlement(str(entry.get("受理标识") or ""))
        cert = cert_no_of(entry)
        boundary = effective_boundary(cert)
        return {
            "ok": True,
            "accept_id": entry.get("受理标识"),
            "受理标识": entry.get("受理标识"),
            "entry": entry,
            "settlement": ledger,
            "boundary_now": boundary,
            "reconciled_eligibility": eligibility_vs_boundary(entry.get("受理序号"), boundary),
        }

    def todo(self, include_done: bool = False) -> dict[str, Any]:
        all_items = todo_items(include_done=True)
        items = todo_items(include_done=include_done)
        return {
            "ok": True,
            "total": len(items),
            "all_accepted": len(all_items),
            "pending_continue": sum(1 for item in all_items if item["可续办"]),
            "items": items,
            "basis": "签名待办与额度日结共用 request 受理记录 + settlement 日结行",
        }

    def settlement(self, date: str | None = None, cert: str | None = None) -> dict[str, Any]:
        rows = settlement_rows(date=date, cert=cert)
        return {
            "ok": True,
            "total": len(rows),
            "deducted_total": sum(int(r.get("扣减额度") or 0) for r in rows
                                   if r.get("扣减状态") == WRITE_OFF_DONE),
            "pending_total": sum(int(r.get("扣减额度") or 0) for r in rows
                                  if r.get("扣减状态") == WRITE_OFF_PENDING),
            "items": rows,
        }

    def trace(self, cert: str) -> dict[str, Any]:
        return trace_certificate(cert)


workflow = SigningWorkflow()
