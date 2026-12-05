"""修订记录领域服务：修订确认生效时按影响范围登记局部重评回执。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services import revaluation

# 回执状态属于修订记录的状态流转，补充到原有状态之后，保留四个既有状态。
AMENDMENT_STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回", "待领取", "已领取"]


class AmendmentService(BaseModuleService):
    MODULE = "amendment"
    ENTITY = "修订记录"
    OPERATION_TERM = "修订确认"
    ACTION_HOLD = None
    # 回执状态是修订记录状态流转的一部分，和修订、受影响条款一起落库。
    TRANSACTION_MODULES = ("revaluation_receipt", "risk_result", "clause")
    LIST_FIELDS = ["修订编号", "修订内容", "修订原因", "生效日期", "负责人", "附注"]
    REQUIRED_FIELDS = ["修订编号", "修订内容", "修订原因"]
    STATUS_ORDER = AMENDMENT_STATUS_ORDER
    ACTION_RULES = {"修订确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def list_entries(self, **kwargs):
        items, total = super().list_entries(**kwargs)
        return [self._view(row) for row in items], total

    def get_entry(self, entry_id):
        row = super().get_entry(entry_id)
        return self._view(row) if row else None

    def _view(self, row):
        receipt = revaluation.find_receipt(row)
        view = dict(row)
        flow = row.get("状态流转", "")
        if receipt is not None and row.get("status") == "已确认":
            flow = f"已确认 → {receipt.get('status')}"
        view["status"] = flow or row.get("status")
        view["状态流转"] = flow
        view["回执编号"] = receipt.get("回执编号", "") if receipt else row.get("回执编号", "")
        view["回执状态"] = receipt.get("status", "") if receipt else ""
        view["影响范围"] = receipt.get("影响范围", "") if receipt else ""
        view["原条款身份"] = receipt.get("原条款身份", "") if receipt else ""
        view["替换条款身份"] = receipt.get("替换条款身份", "") if receipt else ""
        view["替换条款编号"] = receipt.get("替换条款编号", "") if receipt else ""
        view["评估编号"] = receipt.get("评估编号", "") if receipt else ""
        view["无关条款"] = self._untouched(receipt) if receipt else ""
        return view

    @staticmethod
    def _untouched(receipt):
        """列出与回执范围无关、仍可继续办理的条款。"""
        sources = revaluation.split_identities(receipt.get("原条款身份"))
        untouched = []
        for row in revaluation.store.rows("risk_result"):
            if not (row.get("原文身份") or row.get("原文位置")):
                continue
            identity = revaluation.identity_of(row)
            if not identity:
                continue
            if any(revaluation.identities_match(identity, source) for source in sources):
                continue
            if revaluation.identities_match(identity, receipt.get("替换条款身份")):
                continue
            if row.get("有效") is False:
                continue
            if identity not in untouched:
                untouched.append(identity)
        return "、".join(untouched)

    def after_action(self, entry, action):
        if action == self.OPERATION_TERM and entry.get("status") == "已确认":
            self._post(entry)

    def _post(self, entry):
        """把修订落到局部重评回执；重复确认沿用同一条回执。"""
        existing = revaluation.find_receipt(entry)
        if existing is not None:
            return existing
        scope = revaluation.parse_scope(entry)
        if scope is None:
            # 修订没有登记任何实际位置：不产生回执，也不阻塞其他条款。
            entry["回执编号"] = ""
            entry["回执状态"] = "无局部影响"
            return None
        return revaluation.post_revision(entry, scope)

