"""质检抽样领域服务：对已有咨询/回复记录进行质量抽查评分和整改跟踪。"""
from __future__ import annotations

import random
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class QualityService(BaseModuleService):
    MODULE = "quality"
    ENTITY = "质检记录"
    OPERATION_TERM = "登记质检"
    ACTION_HOLD = None
    LIST_FIELDS = ["被检咨询", "质检标准", "抽检评分", "整改意见", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["被检咨询", "质检标准", "抽检评分"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记质检": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    QUALITY_STANDARDS = ["话术规范", "响应时效", "处理准确性", "客户满意度", "安全保障"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f) or "").strip()]
        if missing:
            return None, missing
        try:
            score = float(values.get("抽检评分", 0))
            if score < 0 or score > 100:
                return None, ["抽检评分需在0-100范围"]
        except (ValueError, TypeError):
            return None, ["抽检评分需为数值"]

        standard = str(values.get("质检标准", ""))
        if standard not in self.QUALITY_STANDARDS:
            return None, [f"质检标准需为: {', '.join(self.QUALITY_STANDARDS)}"]

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["抽检评分"] = str(score)
        entry["登记编号"] = entry.get("登记编号") or f"QUAL-{entry['id']:04d}"
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = score < 60
        rows.append(entry)
        return entry, []

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不在可执行范围内"

        if action == "登记质检":
            entry["status"] = "已确认"
            entry["pending"] = False
            # 低评分自动生成整改建议
            score = float(str(entry.get("抽检评分", 100)))
            if score < 60:
                entry["整改意见"] = entry.get("整改意见", "") or "建议立即整改并安排复检"
                entry["abnormal"] = True
            return entry, f"{self.ENTITY}已登记质检"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def sample_for_quality(self, sample_rate: float = 0.1) -> list[dict[str, Any]]:
        """从已确认的咨询记录中随机抽样用于质检。"""
        confirmed = [
            row for row in store.rows("inquiry")
            if row.get("status") == "已确认"
        ]
        sample_size = max(1, int(len(confirmed) * sample_rate))
        return random.sample(confirmed, min(sample_size, len(confirmed)))

    def get_quality_stats(self) -> dict[str, Any]:
        """获取质检评分统计分布。"""
        scores = []
        for row in store.rows(self.MODULE):
            try:
                scores.append(float(str(row.get("抽检评分", 0))))
            except (ValueError, TypeError):
                pass

        if not scores:
            return {"average": 0, "count": 0, "pass_rate": 0}

        avg = sum(scores) / len(scores)
        passed = sum(1 for s in scores if s >= 60)
        return {
            "average": round(avg, 2),
            "count": len(scores),
            "pass_rate": f"{passed/len(scores):.2%}",
            "high_risk": sum(1 for s in scores if s < 30),
            "excellent": sum(1 for s in scores if s >= 90),
        }

    # ---- 漏审抽检凭据：质检从凭据继续办理（核对晚到复核/完成/终止）----

    def list_missed_audit_credentials(self, status: str | None = None) -> list[dict[str, Any]]:
        from app.services.missed_audit import MissedAuditService
        return MissedAuditService().list_credentials(status=status)

    def verify_missed_late_review(self, credential_ref: Any, review_ref: Any = None) -> dict[str, Any]:
        """核对晚到复核是否属于凭据对应的同一预测。"""
        from app.services.missed_audit import MissedAuditService
        return MissedAuditService().verify_late_review(credential_ref, review_ref)

    def complete_missed_audit(self, credential_ref: Any, **kwargs: Any) -> dict[str, Any]:
        from app.services.missed_audit import MissedAuditService
        return MissedAuditService().complete_credential(credential_ref, **kwargs)

    def terminate_missed_audit(self, credential_ref: Any, reason: str, **kwargs: Any) -> dict[str, Any]:
        from app.services.missed_audit import MissedAuditService
        return MissedAuditService().terminate_credential(credential_ref, reason, **kwargs)