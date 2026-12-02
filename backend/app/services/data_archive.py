"""数据归档领域服务：跨模块约束 — 归档前需质量审查通过，归档后数据集只读。

附件类归档（如 R63）另有实体交接约束：
  * 必须凭质量审查签过的实际 T2 交回凭据确认归档；
  * 该凭据须是原库核完封签、盖过签的实际交回单；
  * 交还登记本身、另一袋 Q7 的签署都不能独立放行；
  * 原库未核封签时实物仍在项目交接台，此时不得归档，也不能重新发一张代领。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.custody import (
    custody_bags,
    find_holding,
    physical_return_receipt,
    pickup_by_no,
    stamped_return_receipt,
    validate_range,
)
from app.store import store


class DataArchiveService(BaseModuleService):
    MODULE = "data_archive"
    ENTITY = "归档档案"
    OPERATION_TERM = "确认归档"
    ACTION_HOLD = None
    LIST_FIELDS = ["归档对象", "归档类型", "数据量", "归档日期", "保管期限", "归档人", "归档状态", "备注说明"]
    REQUIRED_FIELDS = ["归档对象", "归档类型", "数据量"]
    STATUS_ORDER = ["待归档", "已归档", "已备份", "已借阅"]
    ACTION_RULES = {"确认归档": "已归档", "执行备份": "已备份", "借阅登记": "已借阅"}
    NEGATIVE_ACTIONS = []

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """确认归档前需质量审查已通过，附件类归档还需逐袋核对实物交回。"""
        if action != "确认归档":
            return None
        archive_target = str(entry.get("归档对象", ""))
        bags = custody_bags(archive_target)
        if bags:
            return self._check_custody_closure(entry, archive_target, bags)

        qc_rows = store.rows("quality_check")
        passed = any(
            r.get("审查对象") == archive_target and r.get("status") == "已通过"
            for r in qc_rows
        )
        if not passed:
            return f"cross_constraint_archive_{archive_target}_quality_not_passed"
        return None

    def _check_custody_closure(
        self, entry: dict[str, Any], report_no: str, bags: list[dict[str, Any]]
    ) -> str | None:
        bag_numbers = [str(row.get("附件袋号", "")) for row in bags]
        # 1) 质量审查必须对 T2 单独核定并签署过。
        t2 = "T2" if "T2" in bag_numbers else bag_numbers[0]
        qc = self._signed_review(report_no, t2)
        if qc is None:
            return (
                f"cross_constraint_archive_{report_no}_quality_not_passed_{t2}"
                f"（未签署的归档不能通过；需质量审查单独核定 {t2}）"
            )
        if qc.get("annex_inspection") != "已交回":
            return f"cross_constraint_archive_{report_no}_{t2}_annex_not_returned"

        # 2) 必须核对盖过签的实际交回单；交还登记或另一袋签署都不行。
        stamped = stamped_return_receipt(t2, report_no)
        if stamped is None:
            physical = physical_return_receipt(t2, report_no)
            if physical is not None:
                pickup = pickup_by_no(str(physical.get("关联代领", "")))
                holder = find_holding(t2) or {}
                return (
                    f"cross_constraint_archive_{report_no}_{t2}_awaiting_original_seal_check"
                    f"（实物已在{holder.get('实际库位', '项目交接台')}双签，原库尚未核封签；"
                    f"凭 {pickup.get('授权报告') if pickup else report_no} 原代领回执交回，"
                    f"不能再重新发一张代领，待原库核封签后从同一审查继续）"
                )
            return f"cross_constraint_archive_{report_no}_{t2}_no_stamped_return_receipt"
        scope_err = validate_range(
            str(stamped.get("关联代领", "")), report_no, t2)
        if scope_err:
            return f"cross_constraint_archive_{report_no}_{t2}_{scope_err}"
        pickup = pickup_by_no(str(stamped.get("关联代领", "")))
        if pickup is None or str(pickup.get("回执编号", "")) != str(stamped.get("回执编号", "")):
            return f"cross_constraint_archive_{report_no}_{t2}_receipt_not_matching_authorization"
        basis = str(qc.get("annex_basis", ""))
        if basis and basis != str(stamped.get("凭据编号", "")):
            return (
                f"cross_constraint_archive_{report_no}_{t2}_signed_on_other_receipt"
                f"（质量审查签署的是 {basis}，与盖签交回单 {stamped.get('凭据编号')} 不一致）"
            )

        # 3) 其余袋逐袋核对：已领出须有盖签交回单，未领出须仍在原库位。
        for row in bags:
            bag_no = str(row.get("附件袋号", ""))
            if bag_no == t2:
                continue
            if str(row.get("领用状态", "")) == "已领出":
                if stamped_return_receipt(bag_no, report_no) is None:
                    holder = find_holding(bag_no) or {}
                    return (
                        f"cross_constraint_archive_{report_no}_{bag_no}_not_returned"
                        f"（{bag_no} 仍未交回，实物在 {holder.get('实际库位', '未知')}，"
                        f"待办：{holder.get('待办环节', '未知')}）"
                    )
            elif str(row.get("实际库位", "")) != str(row.get("保管库位", "")):
                return f"cross_constraint_archive_{report_no}_{bag_no}_not_in_original_slot"
        other_slots = [
            f"{r.get('附件袋号')} 在原库位 {r.get('实际库位', '未知')}"
            for r in bags if str(r.get("附件袋号", "")) != t2
        ]
        entry["交接核对"] = (
            f"{t2} 凭 {stamped.get('凭据编号', '')}（原库已核封签、盖章回单）；"
            + "；".join(other_slots)
        )
        return None

    def _signed_review(self, report_no: str, bag_no: str) -> dict[str, Any] | None:
        return next(
            (
                row for row in store.rows("quality_check")
                if str(row.get("审查对象", "")) == report_no
                and str(row.get("附件袋号", "")) == bag_no
                and row.get("status") == "已通过"
            ),
            None,
        )

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """已归档后，将关联的勘察项目状态标记为已结题，并核销附件交接。"""
        if action in ("确认归档", "执行备份"):
            archive_target = entry.get("归档对象", "")
            if custody_bags(archive_target):
                with store.edit("seal_register"):
                    for seal in store.rows("seal_register"):
                        if str(seal.get("报告编号", "")) != archive_target:
                            continue
                        seal["status"] = "已归档"
                        if str(seal.get("领用状态", "")) == "已领出":
                            seal["保管方"] = "档案室原库"
                            seal["实际库位"] = seal.get("保管库位", "")
                            seal["待办环节"] = ""
            report_rows = store.rows("survey_report")
            report = next((r for r in report_rows if r.get("报告编号") == archive_target), None)
            if report:
                project_name = report.get("所属项目", "")
                with store.edit("project_register"):
                    proj_rows = store.rows("project_register")
                    for proj in proj_rows:
                        if proj.get("项目名称") == project_name:
                            proj["status"] = "已结题"
                            proj["pending"] = False
                            break

    def get_archive_statistics(self) -> dict[str, Any]:
        """归档数据统计。"""
        rows = store.rows(self.MODULE)
        archived = sum(1 for r in rows if r.get("status") in ("已归档", "已备份"))
        return {
            "total_archives": len(rows),
            "archived": archived,
            "pending": len(rows) - archived,
            "archive_rate_pct": round(archived / len(rows) * 100, 1) if rows else 0,
        }
