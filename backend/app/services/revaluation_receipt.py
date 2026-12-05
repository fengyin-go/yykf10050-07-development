"""局部重评回执领域服务：列出影响范围、领取替换条款、作废回执。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import revaluation
from app.store import store


class RevaluationReceiptService(BaseModuleService):
    MODULE = revaluation.RECEIPT_MODULE
    ENTITY = "局部重评回执"
    OPERATION_TERM = "领取替换条款"
    ACTION_HOLD = None
    TRANSACTION_MODULES = ("risk_result", "clause", "amendment")
    LIST_FIELDS = [
        "回执编号",
        "修订编号",
        "影响范围",
        "原条款身份",
        "替换条款身份",
        "替换条款编号",
        "评估编号",
        "领取人",
        "负责人",
        "附注",
    ]
    REQUIRED_FIELDS = ["回执编号", "修订编号", "影响范围"]
    STATUS_ORDER = revaluation.RECEIPT_STATUS_ORDER
    ACTION_RULES = {"领取替换条款": "已领取", "作废回执": "已作废", "撤回记录": "已作废"}
    NEGATIVE_ACTIONS = ["作废回执", "撤回记录"]

    def list_entries(self, **kwargs):
        items, total = super().list_entries(**kwargs)
        return [self._view(row) for row in items], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        row = store.find(self.MODULE, entry_id)
        return self._view(row) if row else None

    def _view(self, row: dict[str, Any]) -> dict[str, Any]:
        target = self._replacement_assessment(row)
        view = dict(row)
        view["新条款可领"] = row.get("status") == "待领取"
        view["唯一替换条款"] = bool(row.get("替换条款ID"))
        view["替换评估编号"] = row.get("评估编号", "")
        view["替换评估状态"] = target.get("status", "") if target else ""
        view["来源修订编号"] = row.get("修订编号", "")
        view["原条款仍可回查"] = True
        return view

    @staticmethod
    def _replacement_assessment(row: dict[str, Any]) -> dict[str, Any] | None:
        assessment_id = row.get("评估ID")
        number = str(row.get("评估编号") or "").strip()
        for candidate in store.rows("risk_result"):
            if assessment_id is not None and candidate.get("id") == assessment_id:
                return candidate
            if number and str(candidate.get("评估编号") or "") == number:
                return candidate
        return None

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"局部重评回执 {entry_id} 不存在"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if action in ("作废回执", "撤回记录"):
            if entry.get("status") == "已作废":
                return entry, "局部重评回执已作废"
            entry["status"] = "已作废"
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, "局部重评回执已作废"
        if entry.get("status") == "已作废":
            return None, "局部重评回执已作废，不能领取"
        if entry.get("status") == "已领取":
            return self._view(entry), (
                f"该回执已领取，替换条款「{entry.get('替换条款编号')}」保持不变"
            )
        receipt = revaluation.claim_receipt(entry)
        return self._view(receipt), (
            f"已领取替换条款「{receipt.get('替换条款编号')}」"
            f"及评估「{receipt.get('评估编号')}」"
        )
