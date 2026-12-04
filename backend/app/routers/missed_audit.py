"""漏审抽检凭据接口。

同一组路由同时挂载在两个前缀下：
- ``/api/missed-audit/...``：资源式主入口；
- ``/api/feature/missed-audit/...``：与 triage_feature 跨模块特性接口同风格。

业务规则全部在 ``app.services.missed_audit`` 中，路由层只做参数提取与回执包装。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from app.services.missed_audit import MissedAuditError, MissedAuditService

router = APIRouter(tags=["漏审抽检凭据"])
svc = MissedAuditService()


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _first(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return default


@router.get("/missed-audit/candidates")
@router.get("/missed-audit-candidates")
@router.get("/missed-candidates")
def missed_candidates(
    date: str | None = Query(default=None, description="按预测实际登记日期过滤 YYYY-MM-DD"),
    day: str | None = Query(default=None),
    stat_date: str | None = Query(default=None),
) -> dict[str, Any]:
    """漏审候选视图：已确认且无人工结论覆盖的预测，同一预测最多一项。"""
    return svc.list_missed_audit_candidates(date=date or day or stat_date)


@router.get("/missed-audit/credentials")
@router.get("/missed-audit")
def list_credentials(status: str | None = Query(default=None)) -> dict[str, Any]:
    rows = svc.list_credentials(status=status)
    return {"ok": True, "items": rows, "credentials": rows, "total": len(rows)}


@router.post("/missed-audit/credentials")
@router.post("/missed-audit")
@router.post("/missed-audit/select")
@router.post("/missed-audit/issue")
async def issue_credential(request: Request) -> dict[str, Any]:
    """主管从候选中选中一笔，发起漏审抽检凭据（按预测幂等）。"""
    data = await _body(request)
    ref = _first(
        data, "prediction_ref", "prediction", "prediction_code", "prediction_id",
        "预测编号", "预测id", "ref", "id",
    )
    if ref in (None, ""):
        return {"ok": False, "message": "请指定要抽查的预测（prediction_ref / 预测编号）"}
    try:
        cred = svc.issue_credential(
            ref,
            date=_first(data, "date", "日期", "统计日期"),
            supervisor=_first(data, "supervisor", "主管"),
            operator=_first(data, "operator", "质检人"),
            remark=_first(data, "remark", "备注说明"),
            candidate=data.get("candidate") if isinstance(data.get("candidate"), dict) else None,
        )
    except MissedAuditError as exc:
        return {"ok": False, "message": str(exc)}
    reused = bool(cred.get("reused"))
    return {
        "ok": True,
        "message": ("该预测已有进行中的漏审抽检凭据，已复用原凭据，未重复创建"
                    if reused else f"漏审抽检凭据 {cred.get('凭据编号')} 已创建，可交质检办理"),
        "created": not reused,
        "reused": reused,
        "credential": cred,
        "entry": cred,
        **cred,
    }


@router.get("/missed-audit/credentials/{cred_ref}")
@router.get("/missed-audit/{cred_ref}")
def get_credential(cred_ref: str) -> dict[str, Any]:
    cred = svc.get_credential(cred_ref)
    if cred is None:
        raise HTTPException(status_code=404, detail=f"漏审抽检凭据 {cred_ref} 不存在")
    return {"ok": True, "credential": cred, "entry": cred, **cred}


@router.post("/missed-audit/credentials/{cred_ref}/claim")
@router.post("/missed-audit/{cred_ref}/claim")
async def claim_credential(cred_ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    try:
        cred = svc.claim_credential(cred_ref, operator=_first(data, "operator", "质检人", "领取人"))
    except MissedAuditError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "message": f"凭据 {cred.get('凭据编号')} 已领取", "credential": cred, "entry": cred}


@router.post("/missed-audit/credentials/{cred_ref}/verify")
@router.post("/missed-audit/credentials/{cred_ref}/verify-review")
@router.post("/missed-audit/credentials/{cred_ref}/check")
@router.post("/missed-audit/{cred_ref}/verify")
@router.post("/missed-audit/{cred_ref}/check")
async def verify_late_review(cred_ref: str, request: Request) -> dict[str, Any]:
    """核对晚到复核是否属于同一预测，并给出完成/终止建议。"""
    data = await _body(request)
    try:
        report = svc.verify_late_review(
            cred_ref,
            review_ref=_first(data, "review_ref", "review_id", "review_code", "复核编号", "复核id"),
            operator=_first(data, "operator", "质检人"),
        )
    except MissedAuditError as exc:
        return {"ok": False, "message": str(exc)}
    return report


@router.post("/missed-audit/credentials/{cred_ref}/reconstruct")
@router.post("/missed-audit/{cred_ref}/reconstruct")
def reconstruct(cred_ref: str) -> dict[str, Any]:
    try:
        return svc.reconstruct_selection(cred_ref)
    except MissedAuditError as exc:
        return {"ok": False, "message": str(exc)}


@router.post("/missed-audit/credentials/{cred_ref}/complete")
@router.post("/missed-audit/credentials/{cred_ref}/finish")
@router.post("/missed-audit/{cred_ref}/complete")
async def complete_credential(cred_ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    try:
        result = svc.complete_credential(
            cred_ref,
            score=_first(data, "score", "抽检评分"),
            conclusion=_first(data, "conclusion", "复查结论", "结论"),
            operator=_first(data, "operator", "质检人"),
            standard=_first(data, "standard", "质检标准"),
            remark=_first(data, "remark", "备注说明"),
        )
    except MissedAuditError as exc:
        return {"ok": False, "message": str(exc)}
    return result


@router.post("/missed-audit/credentials/{cred_ref}/terminate")
@router.post("/missed-audit/{cred_ref}/terminate")
async def terminate_credential(cred_ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    reason = _first(data, "reason", "终止原因", "说明", "message")
    try:
        result = svc.terminate_credential(
            cred_ref, reason=reason, operator=_first(data, "operator", "质检人"),
        )
    except MissedAuditError as exc:
        return {"ok": False, "message": str(exc)}
    return result
