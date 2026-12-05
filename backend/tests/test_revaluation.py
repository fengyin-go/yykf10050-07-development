"""局部重评回执：修订生效、影响范围、重评接续、领取幂等与重启恢复。"""
from __future__ import annotations

import pytest

from app.services import service_for
from app.store import store

AMENDMENT = service_for("amendment")
RISK = service_for("risk_result")
RECEIPT = service_for("revaluation_receipt")
CLAUSE = service_for("clause")

POSITIONS = {
    "甲-2": "甲附件第2段",
    "甲-3": "甲附件第3段",
    "乙-1": "乙正文",
}


def seed_assessments():
    clause_ids = {}
    for number, text in [("甲-2", "赔偿条款"), ("甲-3", "违约金条款"), ("乙-1", "通知送达条款")]:
        entry, _ = CLAUSE.create_entry(
            {"条款编号": number, "条款内容": text, "条款分类": "样例", "负责人": "张三", "附注": ""}
        )
        clause_ids[number] = entry["id"]
    with store.edit("risk_result", "clause"):
        for row in store.rows("risk_result"):
            number = row.get("条款编号")
            if number in POSITIONS:
                position = POSITIONS[number]
                row.update({"原文身份": position, "原文位置": position})
        for row in store.rows("clause"):
            number = row.get("条款编号")
            if number in POSITIONS:
                row["原文身份"] = POSITIONS[number]
    return clause_ids


def new_assessment(number):
    return next(
        row for row in store.rows("risk_result")
        if row.get("原文身份") == POSITIONS[number] and not row.get("来源回执")
    )


def post_amendment(text="甲附件第2、3段并成一段，乙正文没有改"):
    entry, _ = AMENDMENT.create_entry({
        "修订编号": "AM-1",
        "修订内容": text,
        "修订原因": "条款合并",
        "生效日期": "2026-12-05",
        "负责人": "李四",
        "附注": "",
    })
    result, message = AMENDMENT.run_action(entry["id"], "修订确认")
    assert result is not None, message
    return entry["id"]


def test_revision_creates_single_local_receipt_and_marks_scope():
    seed_assessments()
    post_amendment()

    receipts = store.rows("revaluation_receipt")
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["status"] == "待领取"
    assert "甲附件第2段" in receipt["原条款身份"]
    assert "甲附件第3段" in receipt["原条款身份"]
    assert receipt["替换条款身份"] == "甲附件第2-3段"

    for number in ("甲-2", "甲-3"):
        row = new_assessment(number)
        assert row["有效"] is False
        assert row["取代回执"] == receipt["回执编号"]
    assert new_assessment("乙-1")["有效"] is True

    # 修订记录自己有风险重评状态流转，不再是单纯的“已确认”。
    amendment = AMENDMENT.get_entry(store.rows("amendment")[-1]["id"])
    assert amendment["回执编号"] == receipt["回执编号"]
    assert amendment["回执状态"] == "待领取"
    assert amendment["status"] == "已确认 → 待领取"
    assert amendment["替换条款编号"] == ""


def test_old_positions_rejected_unrelated_accepted_and_claim_unique():
    seed_assessments()
    post_amendment()
    old_3 = new_assessment("甲-3")
    old_b = new_assessment("乙-1")
    receipt = store.rows("revaluation_receipt")[0]

    result, message = RISK.run_action(old_3["id"], "评估确认")
    assert result is None
    assert "取代" in message

    result, message = RISK.run_action(old_b["id"], "评估确认")
    assert result is not None
    assert result["status"] == "已确认"

    result, message = RECEIPT.run_action(receipt["id"], "领取替换条款")
    assert result is not None
    fired = store.find("revaluation_receipt", receipt["id"])
    assert fired["status"] == "已领取"
    assert fired["替换条款ID"]
    assert fired["评估ID"]

    # 再领一次仍指向同一个条款和评估，不产生第二个可领身份。
    result, message = RECEIPT.run_action(receipt["id"], "领取替换条款")
    assert result is not None
    again = store.find("revaluation_receipt", receipt["id"])
    assert again["替换条款ID"] == fired["替换条款ID"]
    assert again["评估ID"] == fired["评估ID"]
    new_rows = [
        row for row in store.rows("risk_result")
        if row.get("来源回执") == receipt["回执编号"]
    ]
    assert len(new_rows) == 1
    assert len([
        row for row in store.rows("clause")
        if row.get("来源回执") == receipt["回执编号"]
    ]) == 1


def test_claim_does_not_wait_for_whole_contract_and_new_assessment_confirmable():
    seed_assessments()
    post_amendment()
    # 其余旧评估保持草稿，不要求先全量重跑。
    receipt = store.rows("revaluation_receipt")[0]
    result, _ = RECEIPT.run_action(receipt["id"], "领取替换条款")
    assert result is not None
    assessment_id = store.find("revaluation_receipt", receipt["id"])["评估ID"]
    result, message = RISK.run_action(assessment_id, "评估确认")
    assert result is not None, message
    assert store.find("risk_result", assessment_id)["status"] == "已确认"


def test_replay_amendment_keeps_same_receipt_and_old_signature_readable():
    seed_assessments()
    old_3 = new_assessment("甲-3")
    # 旧意见在修订前已经合法签过。
    RISK.run_action(old_3["id"], "评估确认")
    assert store.find("risk_result", old_3["id"])["status"] == "已确认"

    amendment_id = post_amendment()
    # 修订确认沿用同一条回执。
    result, _ = AMENDMENT.run_action(amendment_id, "修订确认")
    assert result is not None
    assert len(store.rows("revaluation_receipt")) == 1
    receipt = store.rows("revaluation_receipt")[0]
    assert receipt["status"] == "待领取"

    result, _ = RECEIPT.run_action(receipt["id"], "领取替换条款")
    assert result is not None
    receipt_after = store.find("revaluation_receipt", receipt["id"])
    assert receipt_after["评估ID"]
    first_target = (receipt_after["替换条款ID"], receipt_after["评估ID"])

    result, _ = RECEIPT.run_action(receipt["id"], "领取替换条款")
    assert result is not None
    receipt_again = store.find("revaluation_receipt", receipt["id"])
    assert (receipt_again["替换条款ID"], receipt_again["评估ID"]) == first_target

    # 旧签字仍可回查原位置和原文。
    history = store.find("risk_result", old_3["id"])
    assert history is not None
    assert history["status"] == "已确认"
    assert history["原文身份"] == "甲附件第3段"
    assert history["原文内容"] == "违约金条款"


def test_interrupt_before_commit_leaves_nothing_to_resume():
    seed_assessments()

    class Boom(Exception):
        pass

    with pytest.raises(Boom):
        with store.edit("amendment", "revaluation_receipt", "risk_result", "clause"):
            entry, _ = AMENDMENT._create_entry({
                "修订编号": "AM-2",
                "修订内容": "甲附件第2、3段并成一段",
                "修订原因": "条款合并",
                "生效日期": "2026-12-05",
                "负责人": "李四",
                "附注": "",
            })
            AMENDMENT._post(entry)
            raise Boom()

    # 修订、回执和失效标记均未提交。
    assert not any(row.get("修订编号") == "AM-2" for row in store.rows("amendment"))
    assert store.rows("revaluation_receipt") == []
    assert new_assessment("甲-3")["有效"] is True


def test_resume_after_commit_claims_without_reposting():
    seed_assessments()
    post_amendment()
    # 模拟重启：重新取一遍模块服务实例，只打开风险评估工作台。
    risk = service_for("risk_result")
    receipt_service = service_for("revaluation_receipt")
    receipt = store.rows("revaluation_receipt")[0]
    assert receipt["status"] == "待领取"
    result, _ = receipt_service.run_action(receipt["id"], "领取替换条款")
    assert result is not None
    assert len(store.rows("revaluation_receipt")) == 1
    assert len([row for row in store.rows("amendment") if row.get("修订编号") == "AM-1"]) == 1
    # 旧甲仍拒绝，新甲可确认。
    old_3 = new_assessment("甲-3")
    assert risk.run_action(old_3["id"], "评估确认")[0] is None
    assessment_id = store.find("revaluation_receipt", receipt["id"])["评估ID"]
    assert risk.run_action(assessment_id, "评估确认")[0] is not None


def test_unrelated_clause_continues_after_revision_posted_without_new_assessment():
    seed_assessments()
    post_amendment()
    # 尚未生成新评估时，乙正文仍可办理。
    assert not any(row.get("来源回执") for row in store.rows("risk_result"))
    old_b = new_assessment("乙-1")
    result, message = RISK.run_action(old_b["id"], "提交确认")
    assert result is not None, message
    assert result["status"] == "待确认"


def test_receipt_endpoint_lists_unique_replacement():
    seed_assessments()
    post_amendment("甲附件第2、3段并成一段")
    items, total = RECEIPT.list_entries(page=1, size=50)
    assert total == 1
    receipt = store.rows("revaluation_receipt")[0]
    RECEIPT.run_action(receipt["id"], "领取替换条款")
    items, _ = RECEIPT.list_entries(page=1, size=50)
    view = items[0]
    assert view["status"] == "已领取"
    assert view["唯一替换条款"] is True
    assert view["替换条款编号"] == "甲附件第2-3段"
    assert view["替换评估编号"] == store.find("revaluation_receipt", receipt["id"])["评估编号"]
