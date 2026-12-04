"""漏审抽检凭据场景测试。

复刻需求中的完整业务情景：
主管按某日实际登记的预测选中 P12 → 坐席补录同意模型主题的晚到复核 →
质检接过名单时 P12 已离开漏审分组 → 同一咨询多次复核旧记录按实际覆盖归并 →
凭据幂等不重复创建、快照可还原选中条件 → 核对晚到复核属于同一预测后完成/终止。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest


@pytest.fixture(autouse=True)
def isolated_store():
    """Use a temporary sqlite database, reimport app modules."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        db_path = tf.name
    os.environ["WORKBENCH_DB"] = db_path
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]
    yield
    try:
        os.unlink(db_path)
    except OSError:
        pass
    triage = os.path.join(os.path.dirname(db_path), "triage.sqlite3")
    try:
        os.unlink(triage)
    except OSError:
        pass


def _seed_row(module: str, **fields):
    """Append a row to a module, persisting via edit context; return effective id."""
    from app.store import store
    with store.edit(module):
        rows = store.rows(module)
        nid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry = {"id": nid, "pending": False, "abnormal": False}
        entry.update(fields)
        rows.append(entry)
    return entry["id"]


P12_TEXT = "视频播放时画面卡顿没有声音"


def _seed_scenario_data():
    """搭建 P12 故事所需的预测与旧复核记录。"""
    # 某日（2026-12-01）实际登记的一批预测，P12 是主管选中的那笔。
    _seed_row("intent_predict", id=12, 登记编号="P12", status="已确认",
             原始咨询=P12_TEXT, 预测分类="播放体验", 置信度分数="0.72",
             预测时间="2026-12-01 09:30:00", 负责人="模型", 生效版本="v1",
             备注说明="", pending=False, abnormal=False)
    _seed_row("intent_predict", id=13, 登记编号="P13", status="已确认",
             原始咨询="退款申请一直处理中", 预测分类="支付退款", 置信度分数="0.81",
             预测时间="2026-12-01 10:00:00", 负责人="模型", 生效版本="v1",
             备注说明="", pending=False, abnormal=False)
    _seed_row("intent_predict", id=14, 登记编号="P14", status="草稿",
             原始咨询="草稿预测不应入候选", 预测分类="账户登录", 置信度分数="0.2",
             预测时间="2026-12-01 11:00:00", 负责人="模型", 生效版本="v1",
             备注说明="", pending=True, abnormal=False)
    _seed_row("intent_predict", id=15, 登记编号="P15", status="已撤回",
             原始咨询="已撤回预测不应入候选", 预测分类="内容检索", 置信度分数="0.5",
             预测时间="2026-12-01 12:00:00", 负责人="模型", 生效版本="v1",
             备注说明="", pending=False, abnormal=True)
    _seed_row("intent_predict", id=16, 登记编号="P16", status="已确认",
             原始咨询="昨天的预测", 预测分类="账户安全", 置信度分数="0.9",
             预测时间="2026-11-30 09:00:00", 负责人="模型", 生效版本="v1",
             备注说明="", pending=False, abnormal=False)

    # P12 同一咨询的两次旧复核记录：一条草稿、一条已撤回，均无有效人工结论，
    # 不能覆盖 P12（多次旧记录也不得让候选重复）。
    _seed_row("human_review", id=21, 登记编号="HUMA-OLD-1", status="草稿",
              原预测分类="播放体验", 人工判定="", 修正原因="旧记录：复核未完成",
              复核人="", 原始咨询=P12_TEXT, 负责人="旧坐席", 生效版本="v1",
              备注说明="同一咨询的旧复核", pending=True, abnormal=False)
    _seed_row("human_review", id=22, 登记编号="HUMA-OLD-2", status="已撤回",
              原预测分类="播放体验", 人工判定="播放体验", 修正原因="旧记录被撤回",
              复核人="旧坐席", 复核时间="2026-11-28 10:00:00",
              原始咨询=P12_TEXT, 负责人="旧坐席", 生效版本="v1",
              备注说明="同一咨询的重复旧复核", pending=False, abnormal=True)

    # P13 有两条同一预测的已确认复核旧记录（多次复核），应按实际覆盖归并，
    # P13 不再是候选，且候选中每个预测只出现一次。
    _seed_row("human_review", id=23, 登记编号="P13", status="已确认",
              原预测分类="支付退款", 人工判定="支付退款", 修正原因="首次复核同意",
              复核人="坐席甲", 复核时间="2026-12-01 15:00:00",
              负责人="甲", 生效版本="v1", 备注说明="同一预测复核1",
              pending=False, abnormal=False)
    _seed_row("human_review", id=24, 登记编号="P13", status="已确认",
              原预测分类="支付退款", 人工判定="支付退款", 修正原因="再次复核同意",
              复核人="坐席乙", 复核时间="2026-12-01 16:00:00",
              负责人="乙", 生效版本="v1", 备注说明="同一预测复核2",
              pending=False, abnormal=False)


class TestMissedAuditCandidateView:

    def test_candidates_by_day_exclude_non_confirmed_and_covered(self, isolated_store):
        from app.services.missed_audit import MissedAuditService
        _seed_scenario_data()
        svc = MissedAuditService()

        payload = svc.list_missed_audit_candidates(date="2026-12-01")
        codes = [item["预测编号"] for item in payload["items"]]
        assert "P12" in codes
        assert "P13" not in codes          # 已有两条办理复核覆盖
        assert "P14" not in codes          # 草稿
        assert "P15" not in codes          # 已撤回
        assert "P16" not in codes          # 不属于该日
        # 同一预测最多显示一项
        assert len(codes) == len(set(codes))
        assert codes == ["P12"]

        # 不带日期时跨日可见 P12 与 P16
        all_codes = [i["预测编号"] for i in svc.list_candidates()]
        assert "P12" in all_codes and "P16" in all_codes
        assert len(all_codes) == len(set(all_codes))

    def test_old_unhandled_reviews_do_not_cover(self, isolated_store):
        from app.store import store
        from app.services.missed_audit import MissedAuditService
        _seed_scenario_data()
        p12 = next(r for r in store.rows("intent_predict") if r["登记编号"] == "P12")
        covered, matched = MissedAuditService().coverage_for_prediction(p12)
        # 两条旧记录都能按同一咨询匹配上，但都不构成有办理依据的结论
        assert len(matched) == 2
        assert covered == []

    def test_prediction_statuses_untouched_by_candidate_computation(self, isolated_store):
        from app.store import store
        from app.services.missed_audit import MissedAuditService
        _seed_scenario_data()
        MissedAuditService().list_candidates(date="2026-12-01")
        statuses = {r["登记编号"]: r["status"] for r in store.rows("intent_predict")
                    if r["登记编号"] in ("P12", "P14", "P15")}
        assert statuses == {"P12": "已确认", "P14": "草稿", "P15": "已撤回"}


class TestMissedAuditCredentialLifecycle:

    def test_issue_p12_freezes_snapshot_and_is_idempotent(self, isolated_store):
        from app.services.missed_audit import MissedAuditService
        _seed_scenario_data()
        svc = MissedAuditService()

        cred = svc.issue_credential("P12", date="2026-12-01", supervisor="王主管")
        assert cred["status"] == "待领取"
        assert cred["预测编号"] == "P12"
        snap = cred["漏审条件快照"]
        assert snap["missing_conclusion_at_selection"] is True
        assert snap["covered_at_selection"] is False
        assert snap["day_filter"] == "2026-12-01"
        assert snap["prediction"]["登记编号"] == "P12"
        assert snap["selected_by"] == "王主管"

        # 重算候选：P12 仍在漏审分组（尚无结论），但带已有凭据标注
        payload = svc.list_missed_audit_candidates(date="2026-12-01")
        p12_item = next(i for i in payload["items"] if i["预测编号"] == "P12")
        assert p12_item["credential_id"] == cred["id"]
        assert p12_item["credential_status"] == "待领取"

        # 重复选择 / 重算不会反复创建凭据
        again = svc.issue_credential("P12", date="2026-12-01", supervisor="王主管")
        assert again["id"] == cred["id"]
        assert again.get("reused") is True
        assert len(svc.list_credentials()) == 1

        # 模型统计 / 质检服务都能摸到同一视图与凭据
        from app.services.model_stats import ModelStatsService
        from app.services.quality import QualityService
        stats_view = ModelStatsService().list_missed_audit_candidates(date="2026-12-01")
        assert any(i["预测编号"] == "P12" for i in stats_view["items"])
        assert QualityService().list_missed_audit_credentials()[0]["id"] == cred["id"]

        # 最新统计刷新/重算不得反复创建已领取的抽查凭据
        stats_svc = ModelStatsService()
        stats_svc.run_action(1, "刷新统计")  # 种子 model_stats id=1
        stats_svc.compute_current_stats()
        assert len(svc.list_credentials()) == 1
        assert svc.get_credential(cred["id"])["id"] == cred["id"]

    def test_late_agreement_review_leaves_group_and_verify_matches(self, isolated_store):
        from app.store import store
        from app.services.missed_audit import MissedAuditService
        _seed_scenario_data()
        svc = MissedAuditService()
        cred = svc.issue_credential("P12", supervisor="王主管")

        # 另一位坐席刚补录复核更正：同意模型主题（人工判定 == 原预测分类 == 播放体验）
        late_id = _seed_row(
            "human_review", id=31, 登记编号="P12", status="已确认",
            原预测分类="播放体验", 人工判定="播放体验",
            修正原因="补录复核更正：核对后同意模型主题", 复核人="李坐席",
            复核时间="2026-12-02 08:40:00", 负责人="李坐席", 生效版本="v1",
            备注说明="晚到的复核更正", pending=False, abnormal=False,
        )

        # 质检接过名单重算：P12 已不属于缺少结论的分组
        codes = [i["预测编号"] for i in svc.list_candidates(date="2026-12-01")]
        assert "P12" not in codes

        # 核对晚到复核属于同一预测（按复核 id 与编号两种引用）
        report = svc.verify_late_review(cred["id"], review_ref=late_id)
        check = report["target_review_check"]
        assert check["same_prediction"] is True
        assert check["同意模型主题"] is True
        assert report["missed_condition_now"] is False
        assert report["recommendation"] == "terminate"

        report_by_code = svc.verify_late_review(cred["凭据编号"], review_ref="P12")
        assert report_by_code["target_review_check"]["same_prediction"] is True

        # 选中时的漏审条件仍可还原，且与当前覆盖情况对照
        restored = svc.reconstruct_selection(cred["id"])
        assert restored["选中时漏审条件"]["missing_conclusion"] is True
        assert restored["current_recheck"]["covered_now"] is True
        assert restored["selection_snapshot"]["prediction"]["登记编号"] == "P12"

        # 预测本身状态未被改动
        p12 = store.find("intent_predict", 12)
        assert p12["status"] == "已确认"

    def test_terminate_with_reason_uses_late_coverage_basis(self, isolated_store):
        from app.services.missed_audit import MissedAuditError, MissedAuditService
        _seed_scenario_data()
        svc = MissedAuditService()
        cred = svc.issue_credential("P12")
        late_id = _seed_row(
            "human_review", id=32, 登记编号="P12", status="已确认",
            原预测分类="播放体验", 人工判定="播放体验", 修正原因="同意",
            复核人="李坐席", 复核时间="2026-12-02 09:00:00",
            负责人="李", 生效版本="v1", 备注说明="晚到复核",
            pending=False, abnormal=False,
        )
        svc.verify_late_review(cred["id"], review_ref=late_id)

        with pytest.raises(MissedAuditError):
            svc.terminate_credential(cred["id"], "   ")

        result = svc.terminate_credential(
            cred["id"], "晚到复核（P12）已补录且同意模型主题，漏审条件消失，终止抽查",
            operator="质检赵",
        )
        updated = result["credential"]
        assert updated["status"] == "已终止"
        assert "晚到复核" in updated["终止原因"]
        assert updated["终止依据"]["covered_now"] is True
        assert updated["质检人"] == "质检赵"

        with pytest.raises(MissedAuditError):
            svc.terminate_credential(cred["id"], "再次终止")

    def test_complete_when_late_review_belongs_to_other_prediction(self, isolated_store):
        from app.store import store
        from app.services.missed_audit import MissedAuditService
        _seed_scenario_data()
        svc = MissedAuditService()
        cred = svc.issue_credential("P16")  # 2026-11-30 的已确认预测，无复核

        # 一条同主题但属于 P13 的晚到复核，不能冒充 P16 的覆盖
        _seed_row(
            "human_review", id=33, 登记编号="P13", status="已确认",
            原预测分类="支付退款", 人工判定="支付退款", 修正原因="他预测的复核",
            复核人="坐席", 复核时间="2026-12-02 09:00:00",
            负责人="坐席", 生效版本="v1", 备注说明="", pending=False, abnormal=False,
        )
        report = svc.verify_late_review(cred["id"], review_ref=33)
        assert report["target_review_check"]["same_prediction"] is False
        assert report["recommendation"] == "complete"
        assert report["missed_condition_now"] is True

        result = svc.complete_credential(
            cred["id"], score="88", conclusion="质检复核通过，预测主题准确", operator="质检钱",
        )
        updated = result["credential"]
        assert updated["status"] == "已完成"
        assert updated["质检记录id"] is not None
        q = store.find("quality", updated["质检记录id"])
        assert q is not None
        assert q["登记编号"] == "QUAL-MA-0001"
        assert "MA-0001" in q["备注说明"]

        with pytest.raises(Exception):
            svc.complete_credential(cred["id"], score="90")

    def test_generic_action_dispatch_claim_and_verify(self, isolated_store):
        from app.services.missed_audit import MissedAuditService
        _seed_scenario_data()
        svc = MissedAuditService()
        cred = svc.issue_credential("P12")
        entry, msg = svc.run_action(cred["id"], "领取凭据")
        assert entry["status"] == "已领取"
        assert "已领取" in msg
        entry, msg = svc.run_action(cred["id"], "核对晚到复核")
        assert entry is not None
        assert "核对" in msg
        missing, msg = svc.run_action(9999, "领取凭据")
        assert missing is None and "不存在" in msg
        _, msg = svc.run_action(cred["id"], "不存在动作")
        assert "不属于" in msg


class TestMissedAuditHttpApi:

    def test_full_scenario_over_http(self, isolated_store):
        from fastapi.testclient import TestClient
        from app.main import app
        _seed_scenario_data()
        client = TestClient(app)

        resp = client.get("/api/feature/missed-audit/candidates", params={"date": "2026-12-01"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert any(i["预测编号"] == "P12" for i in body["items"])

        resp = client.post("/api/missed-audit/credentials",
                           json={"prediction_ref": "P12", "supervisor": "王主管"})
        assert resp.status_code == 200, resp.text
        issue = resp.json()
        assert issue["ok"] is True
        cred_id = issue["credential"]["id"]
        assert issue["credential"]["漏审条件快照"]["missing_conclusion_at_selection"] is True

        # 幂等：再次发起返回同一凭据
        resp = client.post("/api/missed-audit/credentials", json={"prediction": "P12"})
        again = resp.json()
        assert again["reused"] is True
        assert again["credential"]["id"] == cred_id

        # 通用资源路由也能读到该凭据（missed_audit 别名）
        resp = client.get("/api/missed_audit")
        assert resp.status_code == 200
        assert resp.json()["total"] >= 1

        # 晚到复核补录
        late_id = _seed_row(
            "human_review", id=41, 登记编号="P12", status="已确认",
            原预测分类="播放体验", 人工判定="播放体验", 修正原因="同意模型主题",
            复核人="李坐席", 复核时间="2026-12-02 08:40:00",
            负责人="李", 生效版本="v1", 备注说明="晚到", pending=False, abnormal=False,
        )

        resp = client.post(f"/api/feature/missed-audit/credentials/{cred_id}/verify",
                           json={"review_ref": late_id})
        report = resp.json()
        assert report["target_review_check"]["same_prediction"] is True
        assert report["recommendation"] == "terminate"

        resp = client.post(f"/api/missed-audit/credentials/{cred_id}/terminate",
                           json={"reason": "晚到复核属于同一预测并已覆盖漏审"})
        done = resp.json()
        assert done["ok"] is True
        assert done["credential"]["status"] == "已终止"

        # 缺少终止原因返回业务失败回执（HTTP 200 + ok=False，与统一动作契约一致）
        resp = client.post(f"/api/missed-audit/credentials/{cred_id}/terminate", json={})
        assert resp.json()["ok"] is False

    def test_issue_unknown_prediction_returns_business_failure(self, isolated_store):
        from fastapi.testclient import TestClient
        from app.main import app
        client = TestClient(app)
        resp = client.post("/api/missed-audit/credentials", json={"prediction_ref": "P-NOPE"})
        assert resp.status_code == 200
        assert resp.json()["ok"] is False

    def test_generic_resource_actions_for_credential(self, isolated_store):
        from fastapi.testclient import TestClient
        from app.main import app
        _seed_scenario_data()
        client = TestClient(app)
        created = client.post("/api/missed_audit",
                              json={"values": {"预测编号": "P16", "主管": "周主管"}}).json()
        assert created["ok"] is True, created
        cred_id = created["entry"]["id"]
        acted = client.post(f"/api/missed_audit/{cred_id}/actions",
                            json={"action": "领取凭据"}).json()
        assert acted["ok"] is True
        assert acted["entry"]["status"] == "已领取"
