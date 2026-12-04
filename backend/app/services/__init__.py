"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.inquiry import InquiryService
from app.services.intent_predict import IntentPredictService
from app.services.human_review import HumanReviewService
from app.services.category import CategoryService
from app.services.keyword_lib import KeywordLibService
from app.services.similar_case import SimilarCaseService
from app.services.feedback import FeedbackService
from app.services.routing import RoutingService
from app.services.model_stats import ModelStatsService
from app.services.batch_load import BatchLoadService
from app.services.agent import AgentService
from app.services.escalation import EscalationService
from app.services.template_reply import TemplateReplyService
from app.services.sla import SlaService
from app.services.quality import QualityService
from app.services.knowledge import KnowledgeService
from app.services.label_tool import LabelToolService
from app.services.threshold import ThresholdService
from app.services.missed_audit import MissedAuditService

missed_audit_service = MissedAuditService()

SERVICES: dict[str, BaseModuleService] = {
    "inquiry": InquiryService(),
    "intent_predict": IntentPredictService(),
    "human_review": HumanReviewService(),
    "category": CategoryService(),
    "keyword_lib": KeywordLibService(),
    "similar_case": SimilarCaseService(),
    "feedback": FeedbackService(),
    "routing": RoutingService(),
    "model_stats": ModelStatsService(),
    "batch_load": BatchLoadService(),
    "agent": AgentService(),
    "escalation": EscalationService(),
    "template_reply": TemplateReplyService(),
    "sla": SlaService(),
    "quality": QualityService(),
    "knowledge": KnowledgeService(),
    "label_tool": LabelToolService(),
    "threshold": ThresholdService(),
    # 漏审抽检凭据：独立领域服务，同时以多个 key 暴露给统一资源路由。
    "missed_audit_credential": missed_audit_service,
    "missed_audit": missed_audit_service,
    "missed_sampling": missed_audit_service,
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
