"""代领登记领域服务：库管按封签登记一次有范围的代领权限，完成后核对受理回执。

规则：
  * 授权只能覆盖指定报告的指定附件袋；超出范围的附件不能领用，也不能交回。
  * 权限收回后，外组不能再从同一邀请发起新一笔代领。
  * 撤回只终止新的代领登记，已经签收的 T2 仍须按原回执交回。
  * 档案员可以从已有回执看到办理时实际使用的授权和附件。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.custody import (
    bag_list,
    invitation_recalled,
    is_bag_authorized,
    pickup_by_no,
    seal_row_for,
)
from app.store import store


class ProxyPickupService(BaseModuleService):
    MODULE = "proxy_pickup"
    ENTITY = "代领登记"
    OPERATION_TERM = "发出代领"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "代领编号", "邀请编号", "领用组", "授权报告", "授权附件", "授权范围",
        "代领人", "登记人", "封签核验", "回执编号", "回执核对", "权限状态", "备注说明",
    ]
    REQUIRED_FIELDS = ["代领编号", "邀请编号", "领用组", "授权报告", "授权附件"]
    STATUS_ORDER = ["待登记", "已登记", "已核对回执", "已撤回"]
    ACTION_RULES = {
        "发出代领": "已登记",
        "重投代领": "已登记",
        "核对回执": "已核对回执",
        "撤回代领": "已撤回",
        "收回权限": "已撤回",
    }
    NEGATIVE_ACTIONS = []
    ACTION_FIELDS = {"核对回执": ["回执编号"], "重投代领": ["回执编号"]}

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        report_no = str(entry.get("授权报告", "")).strip()
        if action in ("发出代领", "重投代领"):
            # 同一邀请下权限收回后不得再发起新的代领。
            if invitation_recalled(str(entry.get("邀请编号", ""))):
                return f"custody_invitation_recalled_{entry.get('邀请编号')}"
            bags = bag_list(entry.get("授权附件"))
            if not bags:
                return "custody_pickup_no_authorized_bags"
            if action == "发出代领":
                for bag in bags:
                    seal = seal_row_for(bag, report_no)
                    if seal is None:
                        return f"custody_seal_not_registered_{bag}"
                    if str(seal.get("封签状态", "")).find("模糊") >= 0:
                        return f"custody_seal_illegible_{bag}"
            else:
                # 重投只补发原来的代领登记，不重新校验封签，也不扩大授权。
                original = pickup_by_no(str(entry.get("重投原代领", "")))
                if original is None:
                    return f"custody_reissue_original_missing_{entry.get('重投原代领')}"
                if str(original.get("授权报告", "")) != report_no or not all(
                    is_bag_authorized(original, bag) for bag in bags
                ):
                    return "custody_reissue_scope_expanded"
                entry["回执编号"] = original.get("回执编号", entry.get("回执编号", ""))
                entry["重投说明"] = (
                    f"重投原代领 {original.get('代领编号')}；"
                    f"交回仍沿原授权 {original.get('授权报告')}/{original.get('授权附件')}"
                )
            entry["授权范围"] = entry.get("授权范围") or (
                f"报告 {report_no} 的附件袋 {'、'.join(bags)}"
            )
            entry["权限状态"] = "有效"
            entry["回执核对"] = entry.get("回执核对") or "未收到"
        if action == "核对回执":
            moment = str(entry.get("办理时回执", "")).strip() or str(entry.get("回执编号", "")).strip()
            if not moment:
                return "custody_pickup_receipt_missing"
            pickup_return = find_return_by_receipt(moment)
            if pickup_return is None:
                return f"custody_pickup_receipt_not_accepted_{moment}"
            entry["回执核对"] = "已核对"
            entry["受理回执状态"] = ",".join(
                sorted({str(row.get("status", "")) for row in pickup_return}))
            entry["受理附件"] = "、".join(sorted(
                {str(row.get("附件袋号", "")) for row in pickup_return}))
            entry["办理时回执"] = moment
        if action in ("撤回代领", "收回权限"):
            entry["权限状态"] = "已收回"
            entry["撤回范围"] = "仅终止新的代领登记，已签收附件仍按原回执交回"
        return None

    def _propagate_status_change(self, entry, action, target) -> None:
        """代领发出后，把授权附件袋的领用状态写到原封签登记。"""
        if action not in ("发出代领", "重投代领"):
            return
        report_no = str(entry.get("授权报告", ""))
        with store.edit("seal_register"):
            for bag in bag_list(entry.get("授权附件")):
                seal = seal_row_for(bag, report_no)
                if seal is None:
                    continue
                if action == "重投代领":
                    # 实物已经领出：重投只补登记，不改变实际保管方和库位。
                    continue
                seal["领用状态"] = "已领出"
                seal["实际领用人"] = entry.get("代领人", "")
                seal["实际库位"] = "领用组"
                seal["保管方"] = entry.get("领用组", "外组")
                seal["待办环节"] = "归还原库"

    def receipt_scope(self, entry_id: int) -> dict[str, Any]:
        """档案员从已有回执查看办理时实际使用的授权与附件。"""
        entry = self.get_entry(entry_id)
        if entry is None:
            return {"error": "代领登记不存在"}
        receipts = [
            row for row in store.rows("pickup_return")
            if str(row.get("回执编号", "")) == str(entry.get("回执编号", ""))
        ]
        return {
            "pickup": entry,
            "authorized_report": entry.get("授权报告"),
            "authorized_bags": bag_list(entry.get("授权附件")),
            "actual_report": entry.get("授权报告"),
            "actual_bags": sorted({row.get("附件袋号") for row in receipts}),
            "receipt_checked": entry.get("回执核对"),
            "received_at": entry.get("办理时回执") or entry.get("回执编号"),
            "receipts": receipts,
        }


def find_return_by_receipt(receipt_no: str) -> list[dict[str, Any]] | None:
    rows = [
        row for row in store.rows("pickup_return")
        if str(row.get("回执编号", "")) == str(receipt_no)
    ]
    return rows or None
