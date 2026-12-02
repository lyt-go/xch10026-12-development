"""质量审查领域服务：跨模块约束 — 审查覆盖各数据模块，整改后重置审查状态。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.custody import actual_return_receipt, find_holding
from app.store import store


class QualityCheckService(BaseModuleService):
    MODULE = "quality_check"
    ENTITY = "审查记录"
    OPERATION_TERM = "开始审查"
    ACTION_HOLD = None
    LIST_FIELDS = ["审查对象", "审查类型", "审查标准", "审查结论", "不符合项", "审查人", "审查日期", "备注说明"]
    REQUIRED_FIELDS = ["审查对象", "审查类型", "审查标准"]
    STATUS_ORDER = ["待审查", "审查中", "已通过", "需整改"]
    ACTION_RULES = {
        "开始审查": "审查中",
        "签发意见": "已通过",
        "签署意见": "已通过",
        "退回整改": "需整改",
        "核定附件": "审查中",
    }
    NEGATIVE_ACTIONS = []
    ACTION_METHODS = {"核定附件": "check_annex"}

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """签署意见前需填写审查结论；附件类审查还须已单独核定并采信交回凭据。"""
        if action not in ("签署意见", "签发意见"):
            return None
        conclusion = str(entry.get("审查结论", "")).strip()
        if not conclusion:
            return f"cross_constraint_quality_check_no_conclusion"
        if entry.get("annex_checked") != "是":
            return f"cross_constraint_quality_check_annex_not_inspected"
        if entry.get("annex_inspection", "") != "已交回":
            return f"cross_constraint_quality_check_annex_not_returned"
        # 交接台双签已能证明实物交还，可直接签署；原库核封签是归档环节的要求，
        # 这里只拦“未收回”“待核实”这类根本没有实物凭据的状态。
        return None

    def check_annex(self, entry_id: int, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """单独核定附件实体：质检员逐袋核对实际领用人、库位和实物交回情况。

        确认交回时绑定的是本次审查命中的实际交回凭据编号；未确认则挂起，
        不写任何可被归档采信的凭据。
        """
        confirmed = bool(values.get("confirmed") or values.get("核定交回") == "是")
        note = str(values.get("note") or values.get("核定说明") or "")
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            annex_no = str(entry.get("附件袋号", "")).strip()
            if not annex_no:
                return None, "审查记录未登记附件袋号，无法逐袋核定"
            holding = find_holding(annex_no)
            if holding is None:
                return None, f"附件 {annex_no} 在原封签登记中查无实物"
            entry["annex_checked"] = "是"
            entry["annex_note"] = note
            entry["annex_holder"] = holding.get("实际领用人")
            entry["annex_location"] = holding.get("实际库位")
            entry["annex_pending_step"] = holding.get("待办环节")
            if "审查结论" in values:
                entry["审查结论"] = values["审查结论"]
            if not confirmed:
                entry["annex_inspection"] = "待核实"
                entry["annex_basis"] = ""
                entry["annex_status"] = holding.get("待办环节") or "未收回"
                return entry, f"附件 {annex_no} 已登记待核实，未采信交回"
            receipt = actual_return_receipt(annex_no, entry)
            if receipt is None:
                return None, (
                    f"附件 {annex_no} 尚无质量审查可采信的交回凭据"
                    f"（实物在 {holding.get('实际库位', '未知')}，"
                    f"待办：{holding.get('待办环节', '未知')}）"
                )
            entry["annex_inspection"] = "已交回"
            entry["annex_basis"] = receipt.get("凭据编号") or f"HAND-{annex_no}-{receipt.get('id')}"
            entry["annex_custody"] = receipt["保管方"]
            if str(holding.get("待办环节", "")) == "原库核封签" or str(
                receipt.get("保管方", "")) == "项目交接台":
                entry["annex_status"] = "待原库核封签"
            else:
                entry["annex_status"] = "已核封签"
            return entry, f"附件 {annex_no} 已采信交回凭据 {entry['annex_basis']}"

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """退回整改时，将被审查模块的数据标记为异常待修正。"""
        if action != "退回整改":
            return
        review_target = entry.get("审查对象", "")
        for mod_key in store.module_names():
            if mod_key in ("quality_check", "data_archive"):
                continue
            with store.edit(mod_key):
                mod_rows = store.rows(mod_key)
                for row in mod_rows:
                    if any(
                        str(row.get(f, "")) == review_target
                        for f in ["报告编号", "钻孔编号", "试验编号", "测试编号", "项目编号"]
                    ):
                        row["pending"] = True
                        row["abnormal"] = True

    def audit_all_modules(self) -> dict[str, Any]:
        """对所有模块执行质量审计，返回待整改项列表。"""
        audit_result: dict[str, Any] = {"modules": {}, "total_issues": 0}
        for mod_key in store.module_names():
            if mod_key in ("quality_check", "data_archive"):
                continue
            rows = store.rows(mod_key)
            issues = sum(1 for r in rows if r.get("abnormal"))
            pending = sum(1 for r in rows if r.get("pending"))
            audit_result["modules"][mod_key] = {
                "total": len(rows),
                "issues": issues,
                "pending": pending,
                "clean": len(rows) - issues - pending,
            }
            audit_result["total_issues"] += issues
        return audit_result