"""原库封签登记领域服务：记录每袋实物在哪、谁领出、哪一环还没完成。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.custody import audit_bag, custody_bags
from app.store import store


class SealRegisterService(BaseModuleService):
    MODULE = "seal_register"
    ENTITY = "封签登记"
    OPERATION_TERM = "登记核验"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "封签登记号", "报告编号", "附件袋号", "附件名称", "封签状态",
        "保管库位", "领用状态", "实际领用人", "实际库位", "保管方",
        "待办环节", "备注说明",
    ]
    REQUIRED_FIELDS = ["封签登记号", "报告编号", "附件袋号"]
    STATUS_ORDER = ["待封签", "已封签", "已归档"]
    ACTION_RULES = {"登记核验": "已封签", "核封签": "已归档", "标记待核": "待封签"}
    NEGATIVE_ACTIONS = []

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        if action == "登记核验" and str(entry.get("封签状态", "")).find("模糊") >= 0:
            return f"custody_seal_illegible_{entry.get('附件袋号')}"
        if action == "核封签":
            bag_no = str(entry.get("附件袋号", ""))
            if str(entry.get("领用状态", "")) == "已领出" and str(
                entry.get("保管方", "")) != "档案室原库":
                return f"custody_seal_not_returned_{bag_no}"
            entry["保管方"] = "档案室原库"
            entry["实际库位"] = entry.get("保管库位", "")
            entry["待办环节"] = ""
        return None

    def custody_overview(self, report_no: str | None = None) -> dict[str, Any]:
        """逐袋核对实际领用人、库位与未完成环节。"""
        rows = custody_bags(report_no)
        return {
            "report": report_no,
            "bags": [audit_bag(str(row.get("附件袋号", "")), report_no) for row in rows],
            "on_hand": sum(
                1 for row in rows if str(row.get("实际库位", "")).startswith("原库")
            ),
        }
