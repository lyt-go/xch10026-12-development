"""袋交接登记（代领归还记录）领域服务。

交回按原代领回执办理，并登记实际接收方式：
  * 项目交接台双签  — 有接收人签名，可证明实物交还；原库可能尚未核封签。
  * 原库核封签回单 — 原库核完封签并盖章，是正式归档凭据。
  * 封签照片拷贝 / 无接收人签名的交还申报 — 不能当作交回凭据。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.custody import (
    physical_return_receipt,
    pickup_by_no,
    seal_row_for,
    validate_range,
)
from app.store import store


class PickupReturnService(BaseModuleService):
    MODULE = "pickup_return"
    ENTITY = "归还记录"
    OPERATION_TERM = "登记交回"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "凭据编号", "关联代领", "回执编号", "附件袋号", "交回人", "接收人", "接收人签名",
        "接收方式", "保管方", "原库核封签", "盖章回单", "归还状态", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联代领", "回执编号", "附件袋号", "交回人"]
    STATUS_ORDER = ["待受理", "已受理", "待原库核封签", "已核封签", "已退回"]
    ACTION_RULES = {
        "登记交回": "待受理",
        "交接台签收": "待原库核封签",
        "原库核封签": "已核封签",
        "退回补正": "已退回",
    }
    NEGATIVE_ACTIONS = ["退回补正"]
    ACTION_FIELDS = {
        "登记交回": ["凭据编号", "接收人", "接收人签名", "接收方式", "保管方", "盖章回单"],
        "交接台签收": ["接收人", "接收人签名", "接收方式", "保管方"],
        "原库核封签": ["盖章回单"],
    }

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        report_no, bag_no = self._resolve_scope(entry)
        if report_no is None:
            return f"custody_pickup_not_found_{entry.get('关联代领')}"
        if bag_no is None:
            return "custody_return_bag_missing"

        # 交回必须仍沿原代领授权；照片拷贝、无签名申报可以直接归档为
        # “不可采信”记录，但在评定时不会被任何后续环节采用。
        if action in ("登记交回", "交接台签收", "原库核封签"):
            scope_err = validate_range(str(entry.get("关联代领", "")), report_no, bag_no)
            if scope_err:
                return scope_err
            if str(entry.get("回执编号", "")) != str(
                (pickup_by_no(str(entry.get("关联代领", ""))) or {}).get("回执编号", "")
            ):
                return f"custody_return_receipt_mismatch_{entry.get('回执编号')}"

        if action in ("登记交回", "交接台签收"):
            if action == "交接台签收" or str(entry.get("接收方式", "")) == "交接台双签":
                entry["接收方式"] = "交接台双签"
                entry["保管方"] = entry.get("保管方") or "项目交接台"
            if entry.get("接收方式") == "原库核封签回单":
                entry["保管方"] = "档案室原库"
            if str(entry.get("接收人签名", "")) != "是" or str(
                entry.get("接收方式", "")) not in ("交接台双签", "原库核封签回单"):
                # 照片拷贝、无签名申报仍可留档，但只登记为待核实，不产生
                # 可被质检或归档采信的交回凭据。
                entry["归还状态"] = "不可采信"
                entry["_status_override"] = "待受理"
                return None
            if entry.get("接收方式") == "交接台双签":
                entry["status"] = target
                entry["归还状态"] = "待原库核封签"
                entry["原库核封签"] = "未核"
                entry["盖章回单"] = "否"
            else:
                entry["归还状态"] = "已核封签"
                entry["原库核封签"] = "已核"
                entry["盖章回单"] = "是"
        if action == "原库核封签":
            if str(entry.get("归还状态", "")) != "待原库核封签":
                return f"custody_return_not_awaiting_seal_{entry.get('归还状态')}"
            if str(entry.get("接收人签名", "")) != "是":
                return "custody_return_no_receiver_signature"
            if str(entry.get("接收方式", "")) != "交接台双签":
                return f"custody_return_mode_not_original_seal_check_{entry.get('接收方式')}"
            entry["原库核封签"] = "已核"
            entry["盖章回单"] = "是"
            entry["归还状态"] = "已核封签"
            entry["保管方"] = "档案室原库"
        if action == "退回补正":
            entry["归还状态"] = "已退回"
        return None

    def _propagate_status_change(self, entry, action, target) -> None:
        """原库核封签完成后，把封签登记中的实物归属写回原库。"""
        if action != "原库核封签":
            return
        bag_no = str(entry.get("附件袋号", ""))
        with store.edit("seal_register"):
            for seal in store.rows("seal_register"):
                if str(seal.get("附件袋号", "")) != bag_no:
                    continue
                seal["保管方"] = "档案室原库"
                seal["实际库位"] = seal.get("保管库位", "")
                seal["待办环节"] = ""
                seal["status"] = "已归档"

    def _resolve_scope(self, entry: dict[str, Any]) -> tuple[str | None, str | None]:
        pickup = pickup_by_no(str(entry.get("关联代领", "")))
        if pickup is None:
            return None, None
        return str(pickup.get("授权报告", "")), str(entry.get("附件袋号", ""))

    def return_summary(self, bag_no: str) -> dict[str, Any]:
        """核对某袋实际交回凭据与原库受理进度。"""
        seal = seal_row_for(bag_no)
        receipt = physical_return_receipt(bag_no)
        rows = [
            row for row in store.rows("pickup_return")
            if str(row.get("附件袋号", "")) == bag_no
        ]
        return {
            "bag": bag_no,
            "seal": seal,
            "physical_receipt": receipt,
            "returns": rows,
            "conflict": bool(
                receipt and seal and str(seal.get("待办环节", "")) == "原库核封签"
            ),
        }
