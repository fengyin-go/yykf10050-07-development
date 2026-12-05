"""局部重评回执：修订生效后的影响范围、回执接续与替换条款领取。

修订记录确认生效时，本模块按“实际位置 + 原文身份”解析受影响条款：
- 被替换/合并前的条款登记为已失效，但仍保留原文和已签意见；
- 生成一条局部重评回执，无关条款不受影响；
- 新条款和第一条新风险评估只在领取回执时生成，且回执按修订编号幂等。

所有跨模块写入都在同一个 store.edit(...) 事务内完成；进程在提交前中断时，
修订、回执、失效标记会一起回滚；提交后中断时，回执仍可从同一位置恢复领取。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from app.store import store

RECEIPT_MODULE = "revaluation_receipt"
RECEIPT_FIELDS = [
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
RECEIPT_STATUS_ORDER = ["待领取", "已领取", "已作废"]

SOURCE_FIELD_KEYS = (
    "原条款身份",
    "受影响条款",
    "影响条款",
    "原条款",
    "被替换条款",
    "合并条款",
    "原条款编号",
    "原条款位置",
)
REPLACEMENT_FIELD_KEYS = (
    "替换条款身份",
    "替换条款",
    "新条款身份",
    "合并后条款身份",
    "新条款",
    "替换后条款",
)
REPLACEMENT_NUMBER_KEYS = ("替换条款编号", "新条款编号", "合并后条款编号")
REPLACEMENT_CONTENT_KEYS = ("替换条款内容", "合并后条款内容", "新条款内容")
REPLACEMENT_CATEGORY_KEYS = ("替换条款分类", "新条款分类")
NEGATION_MARKERS = (
    "没有改",
    "未改",
    "没有修改",
    "未修改",
    "不作修改",
    "不变",
    "保持原样",
    "无关",
    "不涉及",
    "不受影响",
    "继续办理",
)

_FULLWIDTH = str.maketrans("０１２３４５６７８９／", "0123456789/")


def normalize(value: Any) -> str:
    text = str(value or "").translate(_FULLWIDTH)
    text = text.replace("　", " ").replace("　", " ")
    text = re.sub(r"\s+", "", text)
    text = text.replace("，", "、").replace(",", "、")
    text = re.sub(r"^(旧|原)", "", text)
    return text


def identity_of(row: dict[str, Any]) -> str:
    """条款/评估的原文身份；没有显式身份时退回条款编号或实际位置。"""
    for key in ("原文身份", "实际位置", "条款编号", "评估编号"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return ""


def identities_match(left: Any, right: Any) -> bool:
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return False
    if a == b:
        return True
    # “甲第3段”和“甲附件第3段”视为同一实际位置。
    return a.replace("附件", "") == b.replace("附件", "")


def split_identities(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    else:
        text = str(value or "")
        parts = re.split(r"[、,，;；|\n]+", text)
    return [part.strip() for part in parts if part.strip()]


_SEGMENT_RE = re.compile(
    r"(甲|乙|丙|丁)(?:附件)?(?:正文)?第\s*"
    r"(?P<numbers>[0-9０-９]+(?:\s*[、,，和及]\s*[0-9０-９]+)*)\s*段"
)
_PLAIN_乙_RE = re.compile(r"乙正文")
_SHORT_RE = re.compile(r"(甲|丙|丁)(?:附件)?\s*(?P<numbers>[0-9０-９]+)\s*段?")


def _identity_for(prefix: str, number: str, has_attachment: bool) -> str:
    if prefix == "甲" or has_attachment:
        return f"{prefix}附件第{int(number)}段"
    return f"{prefix}正文第{int(number)}段"


def extract_identities(text: str) -> list[tuple[str, int, int]]:
    """从修订文字中提取条款身份及来源位置，用于判断“没有改”的无关条款。"""
    found: list[tuple[str, int, int]] = []
    for match in _SEGMENT_RE.finditer(text):
        prefix = match.group(1)
        has_attachment = "附件" in match.group(0)
        for number in re.findall(r"[0-9０-９]+", match.group("numbers")):
            found.append((_identity_for(prefix, number.translate(_FULLWIDTH),
                                        has_attachment), match.start(), match.end()))
    if "乙正文" in text:
        for match in _PLAIN_乙_RE.finditer(text):
            found.append(("乙正文", match.start(), match.end()))
    for match in _SHORT_RE.finditer(text):
        # “甲2”这类简称；已由上面的完整写法捕获的位置不重复添加。
        if any(start <= match.start() < end for _, start, end in found):
            continue
        prefix = match.group(1)
        found.append((_identity_for(prefix, match.group("numbers").translate(_FULLWIDTH), True),
                      match.start(), match.end()))
    return found


def _is_negated(text: str, end: int) -> bool:
    """同一分句内出现否定说法时，该条款视为“没有改”的无关条款。"""
    rest = text[end:]
    stop = re.search(r"[，。；;！？!?\n]", rest)
    clause = rest[:stop.start()] if stop else rest
    return any(marker in clause for marker in NEGATION_MARKERS)


def parse_scope(values: dict[str, Any]) -> dict[str, Any] | None:
    """把修订上登记的影响范围解析成结构化局部重评范围。"""
    values = values or {}
    explicit_sources = [values[key] for key in SOURCE_FIELD_KEYS if values.get(key)]
    sources: list[str] = []
    seen: set[str] = set()

    def add(source: str) -> None:
        key = normalize(source)
        if not key or key in seen:
            return
        seen.add(key)
        sources.append(source)

    if explicit_sources:
        for value in explicit_sources:
            for part in split_identities(value):
                for identity, _, _ in extract_identities(part):
                    add(identity)
                if not extract_identities(part):
                    add(part)
    else:
        text = " ".join(
            str(values.get(key) or "")
            for key in ("影响范围", "受影响范围", "修订内容", "修订原因", "附注")
        )
        for identity, _, end in extract_identities(text):
            if _is_negated(text, end):
                continue
            add(identity)

    if not sources:
        return None

    replacement = ""
    for key in REPLACEMENT_FIELD_KEYS:
        if values.get(key):
            replacement = str(values.get(key)).strip()
            break

    merged = len(sources) > 1
    if not replacement:
        if merged:
            numbers = [int(n) for n in re.findall(r"第\s*([0-9０-９]+)\s*段",
                                                   " ".join(sources))]
            prefix = "甲附件" if all("甲" in source and "乙" not in source for source in sources) else ""
            if numbers and prefix:
                replacement = f"{prefix}第{min(numbers)}-{max(numbers)}段"
            else:
                replacement = "、".join(sources) + "（合并）"
        else:
            replacement = sources[0] + "（替换）"

    summary = (
        f"{'、'.join(sources)}合并为{replacement}"
        if merged
        else f"{sources[0]}替换为{replacement}"
    )
    return {
        "sources": sources,
        "replacement": replacement,
        "merged": merged,
        "summary": summary,
        "replacement_number": next(
            (str(values[key]).strip() for key in REPLACEMENT_NUMBER_KEYS if values.get(key)),
            replacement,
        ),
        "replacement_content": next(
            (str(values[key]).strip() for key in REPLACEMENT_CONTENT_KEYS if values.get(key)),
            "",
        ),
        "replacement_category": next(
            (str(values[key]).strip() for key in REPLACEMENT_CATEGORY_KEYS if values.get(key)),
            "",
        ),
        "owner": str(values.get("负责人") or ""),
    }


def find_receipt(amendment: dict[str, Any]) -> dict[str, Any] | None:
    number = str(amendment.get("修订编号") or "").strip()
    entry_id = amendment.get("id")
    for receipt in store.rows(RECEIPT_MODULE):
        if receipt.get("修订ID") == entry_id:
            return receipt
        if number and str(receipt.get("修订编号") or "").strip() == number:
            return receipt
    return None


def _source_rows(module: str, sources: Iterable[str]) -> list[dict[str, Any]]:
    rows = []
    for row in store.rows(module):
        identity = identity_of(row)
        if any(identities_match(identity, source) for source in sources):
            rows.append(row)
    return rows


def _snapshot_content(sources: list[str], explicit: str = "") -> str:
    if explicit:
        return explicit
    pieces: list[str] = []
    for row in _source_rows("risk_result", sources):
        text = str(row.get("原文内容") or "").strip()
        if text and text not in pieces:
            pieces.append(text)
    for row in _source_rows("clause", sources):
        text = str(row.get("条款内容") or "").strip()
        if text and text not in pieces:
            pieces.append(text)
    if pieces:
        return "\n".join(pieces)
    return "、".join(sources)


def post_revision(amendment: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
    """修订确认后的局部重评落账：只写回执和失效标记，不生成新评估。

    调用方必须已经开启包含 amendment/revaluation_receipt/risk_result/clause 的事务。
    """
    existing = find_receipt(amendment)
    if existing is not None:
        return existing

    rows = store.rows(RECEIPT_MODULE)
    receipt_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    receipt_number = f"LRR-{receipt_id}"
    content = _snapshot_content(scope["sources"], scope.get("replacement_content", ""))
    receipt: dict[str, Any] = {
        "id": receipt_id,
        "回执编号": receipt_number,
        "修订编号": amendment.get("修订编号", ""),
        "修订ID": amendment.get("id"),
        "影响范围": scope["summary"],
        "原条款身份": "、".join(scope["sources"]),
        "替换条款身份": scope["replacement"],
        "替换条款编号": "",
        "替换条款ID": None,
        "替换条款内容": content,
        "评估编号": "",
        "评估ID": None,
        "领取人": "",
        "负责人": scope.get("owner") or amendment.get("负责人", ""),
        "附注": "",
        "合并": bool(scope["merged"]),
        "合并自": "、".join(scope["sources"]) if scope["merged"] else "",
        "status": RECEIPT_STATUS_ORDER[0],
        "pending": True,
        "abnormal": False,
    }
    rows.append(receipt)

    reason = f"已被局部重评回执 {receipt_number} 取代（{scope['summary']}）"
    for row in _source_rows("risk_result", scope["sources"]):
        row["有效"] = False
        row["当前有效"] = False
        row["被取代"] = True
        row["失效原因"] = reason
        row["结果状态"] = "已被局部重评回执取代"
        row["取代回执"] = receipt_number
        invalidation = dict(row)
        invalidation["id"] = None
        receipt.setdefault("失效评估快照", []).append(invalidation)
    for row in _source_rows("clause", scope["sources"]):
        row["当前有效"] = False
        row["失效原因"] = reason
        row["取代回执"] = receipt_number

    amendment["回执编号"] = receipt_number
    amendment["回执ID"] = receipt_id
    amendment["回执状态"] = receipt["status"]
    amendment["影响范围"] = scope["summary"]
    amendment["原条款身份"] = "、".join(scope["sources"])
    amendment["替换条款身份"] = scope["replacement"]
    amendment["替换条款编号"] = ""
    amendment["评估编号"] = ""
    return receipt


def _store(module: str) -> list[dict[str, Any]]:
    return store.rows(module)


def _replacement_clause(receipt: dict[str, Any]) -> dict[str, Any]:
    rows = _store("clause")
    for row in rows:
        if str(row.get("来源回执") or "") == str(receipt["回执编号"]):
            return row
    for row in rows:
        if identities_match(identity_of(row), receipt.get("替换条款身份")) and row.get("当前有效"):
            return row
    clause_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    content = str(receipt.get("替换条款内容") or "").strip() or "、".join(
        split_identities(receipt.get("原条款身份"))
    )
    row = {
        "id": clause_id,
        "条款编号": receipt.get("替换条款编号") or receipt.get("替换条款身份", ""),
        "条款内容": content,
        "条款分类": "修订替换条款",
        "关联合同": "",
        "负责人": receipt.get("负责人", ""),
        "附注": "",
        "原文身份": receipt.get("替换条款身份", ""),
        "实际位置": receipt.get("替换条款身份", ""),
        "父条款身份": receipt.get("原条款身份", ""),
        "合并自": receipt.get("合并自", ""),
        "来源修订": receipt.get("修订编号", ""),
        "来源回执": receipt.get("回执编号", ""),
        "当前有效": True,
        "称谓": "新甲" if "甲" in str(receipt.get("替换条款身份")) else "替换条款",
        "status": "已确认",
        "pending": False,
        "abnormal": False,
    }
    rows.append(row)
    return row


def _replacement_assessment(receipt: dict[str, Any], clause: dict[str, Any]) -> dict[str, Any]:
    from app.model import classify

    rows = _store("risk_result")
    for row in rows:
        if str(row.get("来源回执") or "") == str(receipt["回执编号"]):
            return row
    assessment_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    text = str(clause.get("条款内容") or "")
    try:
        result = classify(text)
    except Exception:  # 分类失败不应阻断回执领取
        result = {"category": "未知", "confidence": 0.0}
    row = {
        "id": assessment_id,
        "评估编号": f"RS-{assessment_id}",
        "条款编号": clause.get("条款编号", ""),
        "风险等级": result["category"],
        "置信度值": str(result["confidence"]),
        "负责人": receipt.get("负责人", ""),
        "附注": "",
        "原文身份": receipt.get("替换条款身份", ""),
        "原文位置": receipt.get("替换条款身份", ""),
        "原文内容": text,
        "来源回执": receipt.get("回执编号", ""),
        "有效": True,
        "当前有效": True,
        "被取代": False,
        "失效原因": "",
        "结果状态": "",
        "status": "草稿",
        "pending": True,
        "abnormal": bool(result.get("confidence", 1.0) < 0.5),
    }
    rows.append(row)
    return row


def claim_receipt(receipt: dict[str, Any], operator: str = "") -> dict[str, Any]:
    """领取替换条款。幂等：同一回执永远只产生一个条款和一个新评估。"""
    if receipt.get("status") == "已作废":
        raise ValueError("局部重评回执已作废，不能领取")

    if receipt.get("替换条款ID") is not None:
        # 已领取过：沿用原条款和原评估，不再生成第二个可领身份。
        clause = next(
            (row for row in _store("clause") if row.get("id") == receipt["替换条款ID"]),
            None,
        )
        assessment = next(
            (row for row in _store("risk_result") if row.get("id") == receipt.get("评估ID")),
            None,
        )
        if clause is None:
            clause = _replacement_clause(receipt)
        if assessment is None:
            assessment = _replacement_assessment(receipt, clause)
    else:
        clause = _replacement_clause(receipt)
        assessment = _replacement_assessment(receipt, clause)

    receipt["替换条款编号"] = clause.get("条款编号", "")
    receipt["替换条款ID"] = clause.get("id")
    receipt["评估编号"] = assessment.get("评估编号", "")
    receipt["评估ID"] = assessment.get("id")
    receipt["status"] = "已领取"
    receipt["pending"] = False
    if operator:
        receipt["领取人"] = operator

    amendment_number = str(receipt.get("修订编号") or "")
    for row in _store("amendment"):
        if row.get("id") == receipt.get("修订ID") or (
            amendment_number and str(row.get("修订编号") or "") == amendment_number
        ):
            row["回执状态"] = "已领取"
            row["替换条款编号"] = clause.get("条款编号", "")
            row["替换条款ID"] = clause.get("id")
            row["评估编号"] = assessment.get("评估编号", "")
            row["评估ID"] = assessment.get("id")
            row["pending"] = False
            break
    return receipt


def receipt_is_claimable(receipt: dict[str, Any] | None) -> bool:
    return bool(receipt) and receipt.get("status") != "已作废"
