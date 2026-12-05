"""风险评估领域服务：确认时按关联的局部重评回执核验原文身份。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import revaluation
from app.store import store


class RiskResultService(BaseModuleService):
    MODULE = "risk_result"
    ENTITY = "风险评估"
    OPERATION_TERM = "评估确认"
    ACTION_HOLD = None
    # 确认时要读回执和条款，领取时还要写条款、回执和修订，因此整组一起事务化。
    TRANSACTION_MODULES = ("revaluation_receipt", "clause", "amendment")
    LIST_FIELDS = ["评估编号", "条款编号", "风险等级", "置信度值", "负责人", "附注"]
    REQUIRED_FIELDS = ["评估编号", "条款编号", "风险等级"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "评估确认": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        "领取替换条款": "已确认",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def list_entries(self, **kwargs):
        items, total = super().list_entries(**kwargs)
        return [self._view(row) for row in items], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        row = store.find(self.MODULE, entry_id)
        return self._view(row) if row else None

    def _view(self, row: dict[str, Any]) -> dict[str, Any]:
        view = dict(row)
        view["原文身份"] = revaluation.identity_of(row)
        view["原文位置"] = row.get("原文位置") or revaluation.identity_of(row)
        view["当前有效性"] = "有效" if row.get("有效", True) else "已失效"
        view["取代回执"] = row.get("取代回执", "")
        view["失效原因"] = row.get("失效原因", "")
        view["来源回执"] = row.get("来源回执", "")
        return view

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action != "领取替换条款":
            return super()._run_action(entry_id, action)

        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        receipt = self._receipt_for(entry)
        if receipt is None:
            return None, "该评估没有关联的局部重评回执，不能领取替换条款"
        if not revaluation.receipt_is_claimable(receipt):
            return None, "局部重评回执已作废，不能领取"
        claimed = revaluation.claim_receipt(receipt)
        # 旧评估保持原有签字状态，只记录本次领取指向。
        entry["领取回执"] = claimed.get("回执编号", "")
        entry["替换条款编号"] = claimed.get("替换条款编号", "")
        entry["替换条款ID"] = claimed.get("替换条款ID")
        entry["新评估编号"] = claimed.get("评估编号", "")
        entry["新评估ID"] = claimed.get("评估ID")
        return self._view(entry), (
            f"已从回执 {claimed.get('回执编号')} 领取替换条款"
            f"「{claimed.get('替换条款编号')}」及评估「{claimed.get('评估编号')}」"
        )

    CONFIRM_ACTIONS = ("评估确认", "提交确认")

    def check_action(self, entry: dict[str, Any], action: str) -> str | None:
        if action not in self.CONFIRM_ACTIONS:
            return None
        receipt = self._receipt_for(entry)
        if receipt is not None:
            identity = revaluation.identity_of(entry)
            if _in_scope(identity, receipt):
                return (
                    f"原文身份「{identity}」已由局部重评回执 "
                    f"{receipt.get('回执编号')} 取代，旧位置不能继续确认；"
                    f"请从回执领取替换后的「{receipt.get('替换条款身份')}」条款"
                )
        if entry.get("有效") is False:
            return f"原文身份「{revaluation.identity_of(entry)}」已失效，不能继续办理"
        return None

    def _receipt_for(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        receipts = store.rows(revaluation.RECEIPT_MODULE)
        receipt_id = entry.get("回执ID")
        if receipt_id is not None:
            for row in receipts:
                if row.get("id") == receipt_id:
                    return row
        number = str(entry.get("回执编号") or "").strip()
        if number:
            for row in receipts:
                if str(row.get("回执编号") or "") == number:
                    return row
        identity = revaluation.identity_of(entry)
        matched = [row for row in receipts if _in_scope(identity, row)]
        if not matched:
            return None
        # 多条回执时优先尚未领取的那条。
        return next(
            (row for row in matched if row.get("status") == "待领取"),
            matched[0],
        )


def _in_scope(identity: str, receipt: dict[str, Any]) -> bool:
    if not identity:
        return False
    # 替换/合并后的新条款本身就是接续对象，可以正常确认。
    if revaluation.identities_match(identity, receipt.get("替换条款身份")):
        return False
    source_ids = revaluation.split_identities(receipt.get("原条款身份"))
    if any(revaluation.identities_match(identity, source) for source in source_ids):
        return True
    # 合并后实际位置变了：新位置覆盖到的旧段落也不能支撑新版本。
    if receipt.get("合并") and _covered_by(receipt.get("替换条款身份", ""), identity):
        return True
    return False


def _covered_by(replacement: str, source: str) -> bool:
    numbers_replacement = revaluation.re.findall(
        r"[0-9]+", replacement.translate(revaluation._FULLWIDTH)
    )
    numbers_source = revaluation.re.findall(
        r"[0-9]+", source.translate(revaluation._FULLWIDTH)
    )
    if not numbers_source or not numbers_replacement:
        return False
    if "甲" not in replacement or "甲" not in source:
        return False
    value = int(numbers_source[0])
    is_range = "-" in replacement or "－" in replacement or "至" in replacement
    if len(numbers_replacement) >= 2 and (is_range or "合并" in replacement):
        low, high = sorted((int(numbers_replacement[0]), int(numbers_replacement[1])))
        return low <= value <= high
    return value in {int(number) for number in numbers_replacement}
