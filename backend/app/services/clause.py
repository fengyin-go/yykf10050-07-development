"""条款抽取领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class ClauseService(BaseModuleService):
    MODULE = "clause"
    ENTITY = "条款"
    OPERATION_TERM = "条款确认"
    ACTION_HOLD = None
    # 条款登记会同步生成风险评估，两者必须一起落库。
    TRANSACTION_MODULES = ("risk_result",)

    def after_create(self, entry):
        from app.model import classify
        from app.store import store
        text = entry.get("条款内容", "")
        if text:
            result = classify(text)
            rr = store.rows("risk_result")
            rid = max((int(r.get("id",0)) for r in rr), default=0) + 1
            rr.append({"id": rid, "评估编号": f"RS-{rid}", "条款编号": entry.get("条款编号",""),
                "风险等级": result["category"], "置信度值": str(result["confidence"]),
                "负责人": entry.get("负责人",""), "附注": "",
                "原文身份": entry.get("原文身份") or entry.get("条款编号",""),
                "原文位置": entry.get("实际位置") or entry.get("条款编号",""),
                "原文内容": text,
                "有效": True, "被取代": False, "失效原因": "", "取代回执": "",
                "status": "草稿", "pending": True, "abnormal": result["confidence"] < 0.5})

    LIST_FIELDS = ["条款编号", "条款内容", "条款分类", "关联合同", "负责人", "附注"]
    REQUIRED_FIELDS = ["条款编号", "条款内容", "条款分类"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"条款确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
