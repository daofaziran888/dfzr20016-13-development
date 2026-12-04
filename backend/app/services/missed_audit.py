"""漏审抽检凭据领域服务。

模型统计的「漏审样本抽查视图」围绕一条可复算的业务链：

1. 候选计算（纯读）：``intent_predict`` 中状态为「已确认」、具备可复算依据
   （稳定编号 + 原始咨询/预测分类）的预测，若不存在「有办理依据的实际人工
   复核结论」覆盖，则列为漏审候选；同一预测（按稳定编号/主键归并）最多一项。
   草稿、待确认、已撤回预测不进入候选，也不会被本服务改写状态。
2. 主管按某日实际登记的预测选中一笔，生成「漏审抽检凭据」，并冻结
   ``漏审条件快照``——复查时仍能还原选中那一刻的漏审条件。
3. 凭据按预测幂等：同一预测存在进行中的凭据时重复选中等价于领取原凭据，
   统计重算/候选刷新都不会反复创建凭据。
4. 质检从凭据继续办理时，可核对晚到复核是否与该预测同一对象（多策略键匹配），
   并据核对结果完成抽查，或填写原因终止这笔抽查（例如晚到复核已覆盖漏审）。

复核与预测的匹配同时兼容仓库内既有口径（``human_review.登记编号 ==
intent_predict.登记编号``）与场景数据可能使用的关联字段（预测编号、咨询编号、
同一咨询文本、备注中的 INQU 编号等）。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

#: 凭据在统一仓库 modules 表中的模块 key（不进入 SEED_ROWS 的 18 个内置模块）。
MISSED_AUDIT_MODULE = "missed_audit_credential"

CREDENTIAL_STATUSES = ["待领取", "已领取", "办理中", "已完成", "已终止"]
OPEN_STATUSES = {"待领取", "已领取", "办理中"}
TERMINAL_STATUSES = {"已完成", "已终止"}

CANDIDATE_RULE = (
    "已确认且可复算的预测，不存在状态为已确认、人工判定非空且与本预测同一对象的人工复核"
)

#: 预测上可能承载日期的字段（「按某日实际登记」）。
PREDICTION_DATE_FIELDS = [
    "预测时间", "预测日期", "预测登记时间", "登记时间", "登记日期",
    "创建时间", "录入时间", "登记日",
]
#: 预测的稳定业务编号字段。
PREDICTION_CODE_FIELDS = [
    "登记编号", "预测编号", "预测登记编号", "业务编号", "prediction_code",
]
#: 复核记录上指向预测的关联字段。
REVIEW_PREDICTION_LINK_FIELDS = [
    "关联预测编号", "预测编号", "预测登记编号", "关联预测", "关联预测编号",
    "预测id", "预测ID", "prediction_id", "prediction_code", "prediction_ref",
    "目标预测编号",
]
#: 预测 / 复核上指向咨询的编号字段。
PREDICTION_CONSULT_CODE_FIELDS = [
    "咨询编号", "关联咨询编号", "咨询登记编号", "咨询号", "咨询ID",
    "inquiry_code", "inquiry_id",
]
REVIEW_CONSULT_CODE_FIELDS = [
    "咨询编号", "关联咨询", "关联咨询编号", "咨询登记编号", "咨询号",
    "咨询ID", "inquiry_code", "inquiry_id",
]
CONSULT_TEXT_FIELDS = ["原始咨询", "咨询内容", "咨询文本"]
#: 复核构成「人工结论 / 办理依据」时要求的字段。
REVIEW_CONCLUSION_FIELDS = ["人工判定", "复核结论", "审核结论"]
REVIEW_BASIS_FIELDS = [
    "复核人", "办理人", "复核时间", "提交时间", "处理时间", "办理依据", "复核结论",
]

_INQU_CODE_RE = re.compile(r"INQU[-_]?0*(\d+)", re.IGNORECASE)
_DATE_RE = re.compile(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})")
_COMPACT_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")


class MissedAuditError(ValueError):
    """漏审抽检业务规则错误（引用不存在、状态不允许、缺少终止原因等）。"""


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def date_key(value: Any) -> str | None:
    """把各种日期写法归一成 ``YYYY-MM-DD``；无法解析返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = _DATE_RE.search(text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return f"{year:04d}-{month:02d}-{day:02d}"
        except ValueError:
            return None
    compact = _COMPACT_DATE_RE.match(text)
    if compact:
        return f"{compact.group(1)}-{compact.group(2)}-{compact.group(3)}"
    return None


def prediction_code(pred: dict[str, Any]) -> str:
    """返回预测的稳定业务编号；缺编号时回退为 ``P<id>``。"""
    for field in PREDICTION_CODE_FIELDS:
        value = pred.get(field)
        if value not in (None, "") and str(value).strip():
            return str(value).strip()
    pred_id = pred.get("id")
    return f"P{pred_id}" if pred_id is not None else ""


def prediction_key(pred: dict[str, Any]) -> tuple[str, str]:
    """同一预测的归并键：优先业务编号，否则用主键。"""
    code = ""
    for field in PREDICTION_CODE_FIELDS:
        value = pred.get(field)
        if value not in (None, "") and str(value).strip():
            code = str(value).strip()
            break
    if code:
        return ("code", code.casefold())
    return ("id", str(pred.get("id", "")))


def _reference_forms(value: Any) -> set[str]:
    """生成一个业务引用的同一标识形式。

    只对「纯数字主键」和 ``P12 / P-12 / p0012`` 这类 P 前缀编号做跨写法桥接；
    带其它字母前缀的完整代码（如 ``HUMA-0003``、``INQU-0001``）只按完整代码
    比较，避免把代码尾部序号抽出来与无关主键误配。
    """
    if value is None:
        return set()
    text = str(value).strip()
    if not text:
        return set()
    forms = {text, text.casefold()}
    if text.isdigit():
        number = int(text)
        forms.update({str(number), f"P{number}", f"p{number}"})
        return forms
    p_match = re.fullmatch(r"[Pp][-_]?0*(\d+)", text)
    if p_match:
        number = int(p_match.group(1))
        forms.update({f"P{number}", f"p{number}", str(number)})
    return forms


def _refs_match(review_value: Any, target_values: list[Any]) -> bool:
    """复核上的引用是否指向目标预测的任一编号形式。"""
    source_forms = _reference_forms(review_value)
    for target in target_values:
        if target is None:
            continue
        if source_forms & _reference_forms(target):
            return True
    return False


def _embedded_inqu_codes(*texts: Any) -> set[str]:
    codes: set[str] = set()
    for text in texts:
        if text is None:
            continue
        for match in _INQU_CODE_RE.finditer(str(text)):
            codes.add(str(int(match.group(1))))
    return codes


def match_review_to_prediction(review: dict[str, Any], pred: dict[str, Any]) -> tuple[bool, str]:
    """判断一条复核记录是否属于给定预测，返回 (是否匹配, 匹配依据)。

    匹配策略按精确度从高到低，任一强键命中即视为同一预测；
    仅预测主题/分类相同不算同一对象（主题一致是复核结论内容，不是身份键）。
    """
    pred_codes: list[Any] = [pred.get(field) for field in PREDICTION_CODE_FIELDS]
    pred_id = pred.get("id")
    if pred_id is not None:
        pred_codes.extend([pred_id, f"P{pred_id}"])

    # 1. 复核记录上的显式预测关联字段。
    for field in REVIEW_PREDICTION_LINK_FIELDS:
        value = review.get(field)
        if value not in (None, "") and _refs_match(value, pred_codes):
            return True, f"复核字段「{field}」指向该预测"

    # 2. 既有统计口径：复核登记编号与预测登记编号一致。
    rev_code = review.get("登记编号")
    if rev_code not in (None, "") and _refs_match(rev_code, pred_codes):
        return True, "复核登记编号与预测编号一致"

    # 3. 同一咨询编号（结构化字段）。
    pred_consult = [pred.get(field) for field in PREDICTION_CONSULT_CODE_FIELDS
                    if pred.get(field) not in (None, "")]
    for field in REVIEW_CONSULT_CODE_FIELDS:
        value = review.get(field)
        if value not in (None, "") and _refs_match(value, pred_consult):
            return True, f"同一咨询编号（复核字段「{field}」）"

    # 4. 同一咨询文本（原文完全一致）。
    pred_texts = [str(pred.get(field) or "").strip()
                  for field in CONSULT_TEXT_FIELDS if pred.get(field)]
    review_texts = [str(review.get(field) or "").strip()
                    for field in CONSULT_TEXT_FIELDS if review.get(field)]
    for rev_text in review_texts:
        if not rev_text:
            continue
        for pred_text in pred_texts:
            if pred_text and rev_text == pred_text:
                return True, "复核与预测的咨询原文一致"

    # 5. 备注/原因中互相引用的 INQU 咨询编号（自动链路常见形态）。
    pred_inqu = _embedded_inqu_codes(
        pred.get("备注说明"), pred.get("原始咨询"), pred.get("咨询内容"),
    )
    review_inqu = _embedded_inqu_codes(
        review.get("备注说明"), review.get("修正原因"), review.get("人工判定"),
        review.get("原始咨询"), review.get("咨询内容"),
    )
    if pred_inqu and review_inqu and (pred_inqu & review_inqu):
        return True, "备注/记录中的咨询编号一致"

    return False, ""


def review_is_handling_record(review: dict[str, Any]) -> bool:
    """复核是否构成「有办理依据的实际人工结论」。

    必须已确认、有人工判定内容，并且具备办理痕迹（复核人/时间等）或登记编号。
    草稿、待确认、已撤回以及空判定的旧记录不计入覆盖。
    """
    if review.get("status") != "已确认":
        return False
    if not any(str(review.get(field) or "").strip() for field in REVIEW_CONCLUSION_FIELDS):
        return False
    if any(str(review.get(field) or "").strip() for field in REVIEW_BASIS_FIELDS):
        return True
    return bool(str(review.get("登记编号") or "").strip())


def coverage_for_prediction(
    pred: dict[str, Any], reviews: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """返回 (有办理依据的覆盖复核, 所有与该预测匹配的复核)。"""
    if reviews is None:
        reviews = store.rows("human_review")
    matched: list[dict[str, Any]] = []
    covered: list[dict[str, Any]] = []
    for review in reviews:
        ok, basis = match_review_to_prediction(review, pred)
        if not ok:
            continue
        brief = {"review": review, "match_basis": basis}
        matched.append(brief)
        if review_is_handling_record(review):
            covered.append(brief)
    return covered, matched


def review_brief(entry: dict[str, Any]) -> dict[str, Any]:
    review = entry.get("review", entry)
    return {
        "复核id": review.get("id"),
        "id": review.get("id"),
        "复核编号": review.get("登记编号", ""),
        "登记编号": review.get("登记编号", ""),
        "原预测分类": review.get("原预测分类", ""),
        "人工判定": review.get("人工判定", ""),
        "复核人": review.get("复核人", ""),
        "复核时间": review.get("复核时间") or review.get("提交时间") or review.get("处理时间", ""),
        "状态": review.get("status", ""),
        "status": review.get("status", ""),
        "匹配依据": entry.get("match_basis", ""),
        "match_basis": entry.get("match_basis", ""),
        "同意模型主题": str(review.get("人工判定") or "").strip()
        == str(review.get("原预测分类") or "").strip()
        and bool(str(review.get("人工判定") or "").strip()),
    }


class MissedAuditService(BaseModuleService):
    """漏审抽检凭据的候选视图、凭据生命周期与晚到复核核对。"""

    MODULE = MISSED_AUDIT_MODULE
    ENTITY = "漏审抽检凭据"
    LIST_FIELDS = [
        "凭据编号", "预测编号", "原始咨询", "预测分类", "状态", "主管", "领取人",
        "质检人", "终止原因", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["预测编号"]
    STATUS_ORDER = CREDENTIAL_STATUSES
    ACTION_RULES = {
        "领取凭据": "已领取",
        "领取": "已领取",
        "开始抽查": "办理中",
        "核对晚到复核": None,
        "完成抽查": "已完成",
        "终止抽查": "已终止",
    }
    NEGATIVE_ACTIONS = ["终止抽查"]

    # ------------------------------------------------------------------ #
    # 候选视图
    # ------------------------------------------------------------------ #

    def coverage_for_prediction(
        self, pred: dict[str, Any], reviews: list[dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """实例方法别名，复用模块级同一套覆盖口径。"""
        return coverage_for_prediction(pred, reviews)

    def _recomputable(self, pred: dict[str, Any]) -> tuple[bool, list[str]]:
        reasons: list[str] = []
        if pred.get("status") != "已确认":
            reasons.append(f"预测状态为「{pred.get('status')}」，不是已确认预测")
        if pred.get("id") is None and not prediction_code(pred):
            reasons.append("缺少可复算的稳定标识")
        if not str(pred.get("原始咨询") or pred.get("咨询内容") or "").strip() \
                and not str(pred.get("预测分类") or "").strip():
            reasons.append("缺少原始咨询或预测分类，无法复算")
        return not reasons, reasons

    def list_candidate_rows(self, date: str | None = None, **_kwargs: Any) -> list[dict[str, Any]]:
        """计算漏审候选明细（纯读，不写任何凭据）。

        - 只保留已确认且可复算的预测；草稿/待确认/已撤回直接排除且不改状态；
        - 同一预测（业务编号或主键归并）最多一项，重复预测行保留最新一条；
        - 已有有办理依据的复核覆盖的预测不再是候选；
        - 已存在进行中凭据的候选仍列出，但标注凭据，保证幂等领取可追溯。
        """
        wanted_day = date_key(date) if date not in (None, "") else None
        predictions = store.rows("intent_predict")

        latest_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for pred in predictions:
            key = prediction_key(pred)
            current = latest_by_key.get(key)
            if current is None or int(pred.get("id", 0) or 0) >= int(current.get("id", 0) or 0):
                latest_by_key[key] = pred

        credentials = store.rows(self.MODULE)
        items: list[dict[str, Any]] = []
        for key, pred in latest_by_key.items():
            if pred.get("status") != "已确认":
                continue
            recomputable, _reasons = self._recomputable(pred)
            if not recomputable:
                continue

            pred_day = None
            raw_date = ""
            for field in PREDICTION_DATE_FIELDS:
                if pred.get(field) not in (None, ""):
                    raw_date = str(pred.get(field))
                    pred_day = date_key(raw_date)
                    if pred_day:
                        break
            if wanted_day is not None and pred_day != wanted_day:
                continue

            covered, matched = coverage_for_prediction(pred)
            if covered:
                # 晚到复核/旧记录已形成实际覆盖：P12 这类项会离开漏审分组。
                continue

            related = self._credentials_for_prediction(pred, credentials)
            open_cred = next((c for c in related if c.get("status") in OPEN_STATUSES), None)
            code = prediction_code(pred)

            items.append({
                "id": pred.get("id"),
                "prediction_id": pred.get("id"),
                "prediction_ref": code or f"P{pred.get('id')}",
                "预测编号": code,
                "prediction_code": code,
                "登记编号": pred.get("登记编号", code),
                "预测日期": pred_day or raw_date[:10],
                "预测时间": pred.get("预测时间", raw_date),
                "原始咨询": pred.get("原始咨询", pred.get("咨询内容", "")),
                "预测分类": pred.get("预测分类", ""),
                "置信度分数": pred.get("置信度分数", ""),
                "预测状态": pred.get("status"),
                "status": pred.get("status"),
                "recomputable": True,
                "missed": True,
                "candidate_rule": CANDIDATE_RULE,
                "覆盖复核数": len(covered),
                "匹配复核数": len(matched),
                "覆盖复核": [review_brief(m) for m in covered],
                "已有凭据": bool(open_cred),
                "open_credential": self._cred_brief(open_cred) if open_cred else None,
                "credential_id": open_cred.get("id") if open_cred else None,
                "凭据编号": open_cred.get("凭据编号") if open_cred else None,
                "credential_status": open_cred.get("status") if open_cred else None,
                "candidate_key": f"{key[0]}:{key[1]}",
            })

        items.sort(key=lambda item: (str(item.get("预测日期") or ""), int(item.get("id") or 0)))
        return items

    def list_candidates(self, date: str | None = None) -> list[dict[str, Any]]:
        """候选列表（直接返回数组，便于服务层调用与断言）。"""
        return self.list_candidate_rows(date=date)

    def list_missed_audit_candidates(self, date: str | None = None, **_kwargs: Any) -> dict[str, Any]:
        """候选视图载荷（列表接口契约：items/total + 视图元信息）。"""
        items = self.list_candidate_rows(date=date)
        return {
            "ok": True,
            "items": items,
            "candidates": items,
            "total": len(items),
            "date": date_key(date) if date else None,
            "rule": CANDIDATE_RULE,
            "generated_at": now_text(),
        }

    # 语义别名，方便按不同命名习惯调用。
    get_missed_candidates = list_candidates
    get_candidates = list_candidates
    fetch_candidates = list_candidates
    missed_candidates = list_candidates
    candidate_view = list_missed_audit_candidates
    get_missed_audit_candidates = list_missed_audit_candidates

    # ------------------------------------------------------------------ #
    # 凭据查询
    # ------------------------------------------------------------------ #

    def _cred_brief(self, cred: dict[str, Any] | None) -> dict[str, Any] | None:
        if not cred:
            return None
        return {
            "id": cred.get("id"),
            "凭据编号": cred.get("凭据编号", cred.get("登记编号", "")),
            "credential_code": cred.get("凭据编号", cred.get("登记编号", "")),
            "预测编号": cred.get("预测编号", ""),
            "prediction_code": cred.get("prediction_code", cred.get("预测编号", "")),
            "预测id": cred.get("预测id", cred.get("prediction_id")),
            "status": cred.get("status", ""),
            "状态": cred.get("status", ""),
            "主管": cred.get("主管", ""),
            "领取人": cred.get("领取人", ""),
            "终止原因": cred.get("终止原因", ""),
            "创建时间": cred.get("创建时间", ""),
        }

    def list_credentials(self, status: str | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(self.MODULE))
        if status:
            rows = [r for r in rows if r.get("status") == status]
        rows.sort(key=lambda r: int(r.get("id", 0) or 0))
        return rows

    def list_missed_credentials(self, status: str | None = None) -> list[dict[str, Any]]:
        return self.list_credentials(status=status)

    def get_credential(self, ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        text = str(ref).strip()
        if not text:
            return None
        rows = store.rows(self.MODULE)
        if text.isdigit():
            hit = next((r for r in rows if int(r.get("id", 0) or 0) == int(text)), None)
            if hit:
                return hit
        for field in ("凭据编号", "登记编号", "credential_code"):
            hit = next((r for r in rows if str(r.get(field) or "").strip() == text), None)
            if hit:
                return hit
        # 引用的是预测编号（如 P12）时，返回该预测最近一笔凭据。
        related = [r for r in rows if str(r.get("预测编号") or r.get("prediction_code") or "").strip() == text]
        if related:
            return sorted(related, key=lambda r: int(r.get("id", 0) or 0))[-1]
        if text.isdigit():
            related = [r for r in rows if str(r.get("预测id") or r.get("prediction_id") or "") == text]
            if related:
                return sorted(related, key=lambda r: int(r.get("id", 0) or 0))[-1]
        return None

    def _resolve_prediction(self, ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        if isinstance(ref, dict):
            ref = ref.get("id") or ref.get("prediction_id") or ref.get("登记编号") or ref.get("预测编号")
        text = str(ref).strip()
        if not text:
            return None
        predictions = store.rows("intent_predict")
        if text.isdigit():
            hit = next((r for r in predictions if int(r.get("id", 0) or 0) == int(text)), None)
            if hit:
                return hit
        for field in PREDICTION_CODE_FIELDS:
            hit = next((r for r in predictions if str(r.get(field) or "").strip() == text), None)
            if hit:
                return hit
        p_match = re.fullmatch(r"[Pp](\d+)", text)
        if p_match:
            number = int(p_match.group(1))
            hit = next((r for r in predictions if int(r.get("id", 0) or 0) == number), None)
            if hit:
                return hit
        hit = next(
            (r for r in predictions
             if str(r.get("登记编号") or "").strip().casefold() == text.casefold()),
            None,
        )
        return hit

    def _find_review(self, ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        text = str(ref).strip()
        reviews = store.rows("human_review")
        if text.isdigit():
            hit = next((r for r in reviews if int(r.get("id", 0) or 0) == int(text)), None)
            if hit:
                return hit
        return next(
            (r for r in reviews if str(r.get("登记编号") or "").strip() == text),
            None,
        )

    def _credentials_for_prediction(
        self, pred: dict[str, Any], credentials: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        rows = credentials if credentials is not None else store.rows(self.MODULE)
        key = prediction_key(pred)
        code = prediction_code(pred)
        result: list[dict[str, Any]] = []
        for cred in rows:
            if cred.get("prediction_key") == f"{key[0]}:{key[1]}":
                result.append(cred)
            elif cred.get("预测id") is not None and str(cred.get("预测id")) == str(pred.get("id")):
                result.append(cred)
            elif code and str(cred.get("预测编号") or cred.get("prediction_code") or "").strip() == code:
                result.append(cred)
        return result

    # ------------------------------------------------------------------ #
    # 发起凭据（主管选中候选 → 交质检）
    # ------------------------------------------------------------------ #

    def issue_credential(
        self,
        prediction_ref: Any = None,
        *,
        date: str | None = None,
        supervisor: str | None = None,
        operator: str | None = None,
        remark: str | None = None,
        candidate: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """为选中的漏审预测创建凭据；同一预测已有进行中凭据时幂等返回原凭据。"""
        pred = self._resolve_prediction(prediction_ref)
        if pred is None and candidate is not None:
            pred = self._resolve_prediction(
                candidate.get("prediction_id") or candidate.get("id")
                or candidate.get("prediction_code") or candidate.get("预测编号")
            )
        if pred is None:
            raise MissedAuditError(f"未找到要抽查的预测：{prediction_ref or candidate}")

        related = self._credentials_for_prediction(pred)
        open_cred = next((c for c in related if c.get("status") in OPEN_STATUSES), None)
        if open_cred is not None:
            # 重算/重复选择都不得反复创建：直接归还已领取的那一笔。
            open_cred["reused"] = True
            return open_cred

        if pred.get("status") != "已确认":
            raise MissedAuditError(
                f"预测 {prediction_code(pred)} 当前为「{pred.get('status')}」，"
                "只能对已确认预测发起漏审抽检；草稿/已撤回预测保持原状态。"
            )
        recomputable, reasons = self._recomputable(pred)
        if not recomputable:
            raise MissedAuditError(f"预测 {prediction_code(pred)} 缺少可复算依据：{'；'.join(reasons)}")

        covered, matched = coverage_for_prediction(pred)
        if covered:
            briefs = "、".join(str(b["review"].get("登记编号") or b["review"].get("id")) for b in covered)
            raise MissedAuditError(
                f"预测 {prediction_code(pred)} 已有有办理依据的复核覆盖（{briefs}），"
                "不属于选中时的漏审分组；如需办理请核对晚到复核后终止原抽查。"
            )

        day = date_key(date) or date_key(
            next((pred.get(f) for f in PREDICTION_DATE_FIELDS if pred.get(f) not in (None, "")), None)
        )
        selected_at = now_text()
        snapshot = {
            "snapshot_version": 1,
            "selected_at": selected_at,
            "selection_date": selected_at[:10],
            "day_filter": day,
            "rule": CANDIDATE_RULE,
            "selected_by": supervisor or operator or "主管",
            "prediction_key": f"{prediction_key(pred)[0]}:{prediction_key(pred)[1]}",
            "prediction_ref": prediction_code(pred) or f"P{pred.get('id')}",
            "prediction": dict(pred),
            "prediction_status_at_selection": pred.get("status"),
            "coverage_reviews_at_selection": [review_brief(m) for m in covered],
            "matching_reviews_at_selection": [review_brief(m) for m in matched],
            "covered_at_selection": bool(covered),
            "missing_conclusion_at_selection": not covered,
            "candidate_reason": "已确认预测在选中时尚无有办理依据的人工结论",
        }

        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            new_id = max((int(r.get("id", 0) or 0) for r in rows), default=0) + 1
            code = prediction_code(pred)
            cred = {
                "id": new_id,
                "凭据编号": f"MA-{new_id:04d}",
                "登记编号": f"MA-{new_id:04d}",
                "credential_code": f"MA-{new_id:04d}",
                "source": "missed_audit",
                "来源": "漏审抽检凭据",
                "status": "待领取",
                "pending": True,
                "abnormal": False,
                "prediction_key": snapshot["prediction_key"],
                "预测id": pred.get("id"),
                "prediction_id": pred.get("id"),
                "预测编号": code,
                "prediction_code": code,
                "预测日期": day or "",
                "原始咨询": pred.get("原始咨询", pred.get("咨询内容", "")),
                "预测分类": pred.get("预测分类", ""),
                "置信度分数": pred.get("置信度分数", ""),
                "主管": supervisor or operator or "",
                "领取人": "",
                "质检人": "",
                "创建时间": selected_at,
                "领取时间": "",
                "完成时间": "",
                "选中日期": day or selected_at[:10],
                "漏审条件快照": snapshot,
                "selection_snapshot": snapshot,
                "晚到复核核对": None,
                "核查记录": [
                    {"时间": selected_at, "动作": "发起凭据", "操作人": snapshot["selected_by"],
                     "说明": "主管从漏审候选中选中该预测，冻结选中时漏审条件"}
                ],
                "质检记录id": None,
                "质检登记编号": "",
                "抽检评分": "",
                "复查结论": "",
                "终止原因": "",
                "负责人": supervisor or operator or "主管",
                "生效版本": "v1.0",
                "备注说明": remark or f"漏审抽检凭据：预测 {code} 选中时缺少对应人工结论",
                "reused": False,
            }
            rows.append(cred)
        return cred

    # HTTP/通用动作层使用的别名。
    create_credential = issue_credential
    create_missed_audit_credential = issue_credential
    issue_missed_audit = issue_credential
    select_candidate = issue_credential
    select = issue_credential
    choose_candidate = issue_credential

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """通用资源登记入口：把 values 灵活映射到发起凭据。"""
        ref = (
            values.get("prediction_ref") or values.get("prediction")
            or values.get("prediction_code") or values.get("prediction_id")
            or values.get("预测编号") or values.get("预测id") or values.get("id")
        )
        if ref in (None, ""):
            return None, ["预测编号"]
        try:
            cred = self.issue_credential(
                ref,
                date=values.get("date") or values.get("日期") or values.get("统计日期"),
                supervisor=values.get("主管") or values.get("supervisor") or values.get("负责人"),
                operator=values.get("operator") or values.get("质检人"),
                remark=values.get("备注说明") or values.get("remark"),
            )
        except MissedAuditError as exc:
            return None, [str(exc)]
        return cred, []

    # ------------------------------------------------------------------ #
    # 质检领取与办理
    # ------------------------------------------------------------------ #

    def claim_credential(self, cred_ref: Any, operator: str | None = None) -> dict[str, Any]:
        cred = self.get_credential(cred_ref)
        if cred is None:
            raise MissedAuditError(f"漏审抽检凭据 {cred_ref} 不存在")
        if cred.get("status") in TERMINAL_STATUSES:
            raise MissedAuditError(f"凭据 {cred.get('凭据编号')} 已终态（{cred.get('status')}），不能再领取")
        actor = operator or cred.get("质检人") or cred.get("领取人") or "质检"
        with store.edit(self.MODULE):
            row = store.find(self.MODULE, cred["id"])
            if row.get("status") == "待领取":
                row["status"] = "已领取"
                row["pending"] = True
                row["领取人"] = actor
                row["质检人"] = row.get("质检人") or actor
                row["领取时间"] = now_text()
            row.setdefault("核查记录", []).append(
                {"时间": now_text(), "动作": "领取凭据", "操作人": actor,
                 "说明": f"质检领取凭据 {row.get('凭据编号')}"})
        return self.get_credential(cred["id"])

    def start_handling(self, cred_ref: Any, operator: str | None = None) -> dict[str, Any]:
        cred = self.get_credential(cred_ref)
        if cred is None:
            raise MissedAuditError(f"漏审抽检凭据 {cred_ref} 不存在")
        if cred.get("status") in TERMINAL_STATUSES:
            raise MissedAuditError("凭据已终态，不能开始办理")
        actor = operator or cred.get("领取人") or "质检"
        with store.edit(self.MODULE):
            row = store.find(self.MODULE, cred["id"])
            row["status"] = "办理中"
            row["pending"] = True
            row["质检人"] = row.get("质检人") or actor
            row.setdefault("核查记录", []).append(
                {"时间": now_text(), "动作": "开始抽查", "操作人": actor, "说明": "质检开始办理该笔漏审抽查"})
        return self.get_credential(cred["id"])

    # ------------------------------------------------------------------ #
    # 晚到复核核对
    # ------------------------------------------------------------------ #

    def _live_prediction_for_cred(self, cred: dict[str, Any]) -> dict[str, Any]:
        pred = self._resolve_prediction(
            cred.get("预测id") or cred.get("prediction_id")
            or cred.get("预测编号") or cred.get("prediction_code")
        )
        if pred is not None:
            return pred
        snapshot = cred.get("漏审条件快照") or cred.get("selection_snapshot") or {}
        frozen = snapshot.get("prediction")
        if isinstance(frozen, dict):
            return frozen
        return {
            "id": cred.get("预测id"),
            "登记编号": cred.get("预测编号"),
            "原始咨询": cred.get("原始咨询", ""),
            "预测分类": cred.get("预测分类", ""),
            "status": "已确认",
        }

    def verify_late_review(
        self, cred_ref: Any, review_ref: Any = None, *, operator: str | None = None,
    ) -> dict[str, Any]:
        """核对晚到复核是否属于凭据对应的同一预测，并给出办理建议。"""
        cred = self.get_credential(cred_ref)
        if cred is None:
            raise MissedAuditError(f"漏审抽检凭据 {cred_ref} 不存在")
        pred = self._live_prediction_for_cred(cred)
        reviews = store.rows("human_review")

        target_check: dict[str, Any] | None = None
        target_review = None
        if review_ref not in (None, ""):
            target_review = self._find_review(review_ref)
            if target_review is None:
                raise MissedAuditError(f"复核记录 {review_ref} 不存在，无法核对")
            same, basis = match_review_to_prediction(target_review, pred)
            target_check = {
                "复核id": target_review.get("id"),
                "复核编号": target_review.get("登记编号", ""),
                "same_prediction": same,
                "同一预测": same,
                "match_basis": basis,
                "匹配依据": basis,
                "复核状态": target_review.get("status", ""),
                "原预测分类": target_review.get("原预测分类", ""),
                "人工判定": target_review.get("人工判定", ""),
                "复核人": target_review.get("复核人", ""),
                "同意模型主题": str(target_review.get("人工判定") or "").strip()
                == str(target_review.get("原预测分类") or "").strip()
                and bool(str(target_review.get("人工判定") or "").strip()),
                "与凭据预测主题一致": str(target_review.get("人工判定") or "").strip()
                == str(pred.get("预测分类") or "").strip()
                and bool(str(pred.get("预测分类") or "").strip()),
            }

        covered, matched = coverage_for_prediction(pred, reviews)
        snapshot = cred.get("漏审条件快照") or cred.get("selection_snapshot") or {}
        snapshot_covered_ids = {
            b.get("复核id") for b in snapshot.get("coverage_reviews_at_selection", [])
        }
        covering_briefs = [review_brief(m) for m in covered]
        matching_briefs = [review_brief(m) for m in matched]
        late_briefs = [
            b for b in covering_briefs if b.get("复核id") not in snapshot_covered_ids
        ]
        still_missed = not covered

        if target_check is not None:
            if target_check["same_prediction"] and target_check["复核状态"] == "已确认" \
                    and str(target_check["人工判定"]).strip():
                recommendation = "terminate"
                message = (
                    f"晚到复核 {target_check['复核编号'] or target_check['复核id']} 经核对属于同一预测"
                    f"（{target_check['匹配依据']}），已形成人工结论覆盖，选中时的漏审条件消失，"
                    "可终止本笔抽查并注明晚到复核已覆盖。"
                )
            elif target_check["same_prediction"]:
                recommendation = "complete"
                message = "晚到复核属于同一预测，但尚未形成已确认的人工结论，漏审条件仍需质检办理，可完成抽查。"
            else:
                recommendation = "complete"
                message = "指定复核与凭据预测不是同一对象，不能作为该预测的覆盖依据；质检应照常完成本笔抽查。"
        elif covered:
            recommendation = "terminate"
            message = f"该预测当前已有 {len(covered)} 条同一预测的办理复核覆盖，建议终止本笔漏审抽查并记录依据。"
        else:
            recommendation = "complete"
            message = "当前仍无同一预测的人工结论覆盖，漏审条件成立，质检可继续完成抽查。"

        report = {
            "ok": True,
            "message": message,
            "credential_id": cred.get("id"),
            "凭据编号": cred.get("凭据编号", ""),
            "status": cred.get("status", ""),
            "prediction": {
                "id": pred.get("id"),
                "预测编号": prediction_code(pred),
                "原始咨询": pred.get("原始咨询", ""),
                "预测分类": pred.get("预测分类", ""),
                "状态": pred.get("status", ""),
            },
            "target_review_check": target_check,
            "matching_reviews": matching_briefs,
            "covering_reviews": covering_briefs,
            "late_covering_reviews": late_briefs,
            "missed_condition_now": still_missed,
            "漏审条件当前仍成立": still_missed,
            "selection_snapshot": snapshot,
            "recommendation": recommendation,
            "建议动作": "terminate" if recommendation == "terminate" else "complete",
            "checked_at": now_text(),
        }

        with store.edit(self.MODULE):
            row = store.find(self.MODULE, cred["id"])
            row["晚到复核核对"] = target_check or {
                "checked_at": report["checked_at"],
                "same_prediction": bool(covered),
                "covering_count": len(covered),
                "recommendation": recommendation,
            }
            row.setdefault("核查记录", []).append({
                "时间": report["checked_at"],
                "动作": "核对晚到复核",
                "操作人": operator or cred.get("质检人") or "质检",
                "说明": message,
                "核对结果": target_check,
            })
        return report

    check_late_review = verify_late_review
    verify_review = verify_late_review
    check_review = verify_late_review

    def reconstruct_selection(self, cred_ref: Any) -> dict[str, Any]:
        """还原凭据选中那一刻的漏审条件（快照 + 与当前覆盖情况的对照）。"""
        cred = self.get_credential(cred_ref)
        if cred is None:
            raise MissedAuditError(f"漏审抽检凭据 {cred_ref} 不存在")
        snapshot = cred.get("漏审条件快照") or cred.get("selection_snapshot") or {}
        pred = self._live_prediction_for_cred(cred)
        covered, matched = coverage_for_prediction(pred)
        return {
            "ok": True,
            "credential_id": cred.get("id"),
            "凭据编号": cred.get("凭据编号", ""),
            "current_status": cred.get("status", ""),
            "selection_snapshot": snapshot,
            "选中时漏审条件": {
                "selected_at": snapshot.get("selected_at"),
                "day_filter": snapshot.get("day_filter"),
                "prediction_ref": snapshot.get("prediction_ref"),
                "prediction_status": snapshot.get("prediction_status_at_selection"),
                "missing_conclusion": snapshot.get("missing_conclusion_at_selection"),
                "coverage_reviews": snapshot.get("coverage_reviews_at_selection", []),
                "rule": snapshot.get("rule", CANDIDATE_RULE),
            },
            "current_recheck": {
                "prediction_status": pred.get("status"),
                "covered_now": bool(covered),
                "covering_reviews": [review_brief(m) for m in covered],
                "matching_reviews": [review_brief(m) for m in matched],
                "missed_condition_now": not covered,
            },
        }

    # ------------------------------------------------------------------ #
    # 完成 / 终止
    # ------------------------------------------------------------------ #

    def complete_credential(
        self,
        cred_ref: Any,
        *,
        score: Any = None,
        conclusion: str | None = None,
        operator: str | None = None,
        standard: str | None = None,
        remark: str | None = None,
    ) -> dict[str, Any]:
        """质检完成抽查：登记一条 quality 质检记录并把凭据置为已完成。"""
        cred = self.get_credential(cred_ref)
        if cred is None:
            raise MissedAuditError(f"漏审抽检凭据 {cred_ref} 不存在")
        if cred.get("status") in TERMINAL_STATUSES:
            raise MissedAuditError(f"凭据 {cred.get('凭据编号')} 已{cred.get('status')}，不能重复完成")

        score_value = 85.0
        if score not in (None, ""):
            try:
                score_value = float(str(score).strip())
            except (ValueError, TypeError):
                raise MissedAuditError("抽检评分需为 0-100 的数值")
            if not 0 <= score_value <= 100:
                raise MissedAuditError("抽检评分需在 0-100 范围")
        standard_value = standard or "处理准确性"
        from app.services.quality import QualityService
        valid_standards = QualityService.QUALITY_STANDARDS
        if standard_value not in valid_standards:
            standard_value = "处理准确性"

        actor = operator or cred.get("质检人") or cred.get("领取人") or "质检"
        code = cred.get("预测编号") or f"P{cred.get('预测id')}"
        quality_values = {
            "被检咨询": f"{code} {str(cred.get('原始咨询') or '')[:40]}".strip(),
            "质检标准": standard_value,
            "抽检评分": str(int(score_value) if score_value.is_integer() else score_value),
            "整改意见": "",
            "登记编号": f"QUAL-MA-{int(cred['id']):04d}",
            "负责人": actor,
            "生效版本": "v1.0",
            "备注说明": (
                f"来源：漏审抽检凭据 {cred.get('凭据编号')}；"
                f"被检预测 {code}（{cred.get('预测分类') or '未知主题'}）；"
                f"复查结论：{conclusion or remark or '质检已完成漏审抽查'}"
            ),
        }
        quality_entry, missing = QualityService().create_entry(quality_values)
        if missing or quality_entry is None:
            raise MissedAuditError(f"质检记录登记失败：{'、'.join(missing) if missing else '未知原因'}")

        finished_at = now_text()
        with store.edit(self.MODULE):
            row = store.find(self.MODULE, cred["id"])
            row["status"] = "已完成"
            row["pending"] = False
            row["abnormal"] = score_value < 60
            row["质检人"] = actor
            row["领取人"] = row.get("领取人") or actor
            row["完成时间"] = finished_at
            row["抽检评分"] = quality_values["抽检评分"]
            row["复查结论"] = conclusion or remark or "质检已完成漏审抽查"
            row["质检记录id"] = quality_entry.get("id")
            row["质检登记编号"] = quality_entry.get("登记编号")
            row.setdefault("核查记录", []).append({
                "时间": finished_at,
                "动作": "完成抽查",
                "操作人": actor,
                "说明": row["复查结论"],
                "质检记录编号": quality_entry.get("登记编号"),
                "评分": quality_values["抽检评分"],
            })
        updated = self.get_credential(cred["id"])
        return {
            "ok": True,
            "message": f"漏审抽检凭据 {updated.get('凭据编号')} 已完成，并登记质检记录 {quality_entry.get('登记编号')}",
            "credential": updated,
            "entry": updated,
            "quality_record": quality_entry,
        }

    def finish_credential(self, cred_ref: Any, **kwargs: Any) -> dict[str, Any]:
        return self.complete_credential(cred_ref, **kwargs)

    complete = complete_credential
    finish = complete_credential

    def terminate_credential(
        self,
        cred_ref: Any,
        reason: str | None = None,
        *,
        operator: str | None = None,
    ) -> dict[str, Any]:
        """终止这笔抽查，必须给出原因；同时附当前复核覆盖核对依据。"""
        cred = self.get_credential(cred_ref)
        if cred is None:
            raise MissedAuditError(f"漏审抽检凭据 {cred_ref} 不存在")
        if cred.get("status") in TERMINAL_STATUSES:
            raise MissedAuditError(f"凭据 {cred.get('凭据编号')} 已{cred.get('status')}，不能重复终止")
        reason_text = str(reason or "").strip()
        if not reason_text:
            raise MissedAuditError("终止漏审抽检必须说明原因（例如晚到复核已覆盖同一预测）")

        pred = self._live_prediction_for_cred(cred)
        covered, matched = coverage_for_prediction(pred)
        actor = operator or cred.get("质检人") or cred.get("领取人") or "质检"
        terminated_at = now_text()
        basis = {
            "终止时核对时间": terminated_at,
            "同一预测匹配复核": [review_brief(m) for m in matched],
            "有办理依据覆盖": [review_brief(m) for m in covered],
            "covered_now": bool(covered),
        }
        with store.edit(self.MODULE):
            row = store.find(self.MODULE, cred["id"])
            row["status"] = "已终止"
            row["pending"] = False
            row["abnormal"] = False
            row["质检人"] = row.get("质检人") or actor
            row["终止原因"] = reason_text
            row["终止时间"] = terminated_at
            row["终止依据"] = basis
            row.setdefault("核查记录", []).append({
                "时间": terminated_at,
                "动作": "终止抽查",
                "操作人": actor,
                "说明": reason_text,
                "终止依据": basis,
            })
        updated = self.get_credential(cred["id"])
        return {
            "ok": True,
            "message": f"漏审抽检凭据 {updated.get('凭据编号')} 已终止：{reason_text}",
            "credential": updated,
            "entry": updated,
            "termination_basis": basis,
        }

    terminate = terminate_credential

    # ------------------------------------------------------------------ #
    # 统一资源动作分派（POST /api/{module}/{id}/actions）
    # ------------------------------------------------------------------ #

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        cred = self.get_credential(entry_id)
        if cred is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        try:
            if action in ("领取凭据", "领取"):
                updated = self.claim_credential(entry_id)
                return updated, f"{self.ENTITY}已领取"
            if action in ("开始抽查", "开始办理", "受理抽查"):
                updated = self.start_handling(entry_id)
                return updated, f"{self.ENTITY}已进入办理中"
            if action in ("核对晚到复核", "核对复核", "晚到复核核对"):
                report = self.verify_late_review(entry_id)
                check = report.get("target_review_check")
                if check and not check.get("same_prediction"):
                    msg = "晚到复核与凭据预测不属于同一预测，需质检继续办理"
                elif report.get("recommendation") == "terminate":
                    msg = "晚到复核属于同一预测且已覆盖漏审条件，可终止抽查"
                else:
                    msg = "已核对晚到复核，漏审条件仍成立，可完成抽查"
                return self.get_credential(entry_id), msg
            if action in ("完成抽查", "完成凭据", "完成"):
                result = self.complete_credential(entry_id)
                return result["entry"], result["message"]
            if action in ("终止抽查", "终止凭据", "终止"):
                result = self.terminate_credential(
                    entry_id, "质检核对后终止本笔漏审抽查（通用动作未携带具体原因）")
                return result["entry"], result["message"]
        except MissedAuditError as exc:
            return cred, str(exc)
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"


# 模块级便捷函数，方便测试与其他服务直接复用同一套候选口径。

def compute_missed_candidates(date: str | None = None) -> list[dict[str, Any]]:
    return MissedAuditService().list_candidate_rows(date=date)


def list_missed_candidates(date: str | None = None) -> list[dict[str, Any]]:
    return MissedAuditService().list_candidates(date=date)


def issue_missed_audit_credential(prediction_ref: Any, **kwargs: Any) -> dict[str, Any]:
    return MissedAuditService().issue_credential(prediction_ref, **kwargs)


def create_missed_audit_credential(prediction_ref: Any, **kwargs: Any) -> dict[str, Any]:
    return MissedAuditService().issue_credential(prediction_ref, **kwargs)
