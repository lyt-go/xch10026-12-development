"""附件袋交接与代领的共享规则。

这里的函数只做查询和判定，状态流转仍在各领域服务里完成。

要点：
  * 代领权限有范围（授权报告 + 授权附件袋），超出范围不能领用或交回。
  * 实物交回凭据必须是“有接收人签名”的交接记录：
      保管权交接台双签，或原库核过封签的盖章回单。
    封签照片拷贝、没有接收人签名的交还申报、另一袋的审查都不是本袋的交回凭据。
  * 交叉引用一律按袋号比对，Q7 的审查永远不能顶替 T2。

场景示例（R63）：
  R63 的岩芯鉴定袋 Q7 仍在原库位；土工试验袋 T2 已在外组手里，
  后在项目交接台完成实物双签，原库尚未核封签。
"""
from __future__ import annotations

import re
from typing import Any

from app.store import store

_BAG_SPLIT = re.compile(r"[、,，;；/\s]+")

RECEIPT_MODES_PHYSICAL = ("交接台双签", "原库核封签回单")
PHOTO_MODES = ("封签照片拷贝", "照片拷贝", "封签照片")
UNSIGNED_MODES = ("口头申报", "交还申报", "库位交接簿签收", "无签名申报")


def bag_list(value: Any) -> list[str]:
    """把“Q7、T2”这类授权附件写法拆成袋号列表。"""
    return [part for part in _BAG_SPLIT.split(str(value or "").strip()) if part]


def is_bag_authorized(row: dict[str, Any], bag_no: str) -> bool:
    return str(bag_no or "").strip() in bag_list(row.get("授权附件"))


def has_receiver_signature(row: dict[str, Any]) -> bool:
    return str(row.get("接收人签名", "")) == "是"


# ---------------------------------------------------------------------------
# 封签登记（原库）查询
# ---------------------------------------------------------------------------

def seal_row_for(bag_no: str, report_no: str | None = None) -> dict[str, Any] | None:
    """按袋号取原库封签登记；同一袋号有多条时取最新一条。"""
    matches = [
        row for row in store.rows("seal_register")
        if str(row.get("附件袋号", "")) == str(bag_no)
        and (not report_no or str(row.get("报告编号", "")) == str(report_no))
    ]
    return max(matches, key=lambda row: int(row.get("id", 0)), default=None)


def find_holding(bag_no: str) -> dict[str, Any] | None:
    """原接件待核时，从封签登记查实物在谁手里、哪一环未完成。"""
    row = seal_row_for(bag_no)
    if row is None:
        return None
    return {
        "封签登记号": row.get("封签登记号", ""),
        "报告编号": row.get("报告编号", ""),
        "附件袋号": row.get("附件袋号", ""),
        "附件名称": row.get("附件名称", ""),
        "封签状态": row.get("封签状态", ""),
        "实际领用人": row.get("实际领用人", ""),
        "实际库位": row.get("实际库位", ""),
        "保管方": row.get("保管方", ""),
        "待办环节": row.get("待办环节", ""),
        "status": row.get("status", ""),
        "id": row.get("id"),
    }


def custody_bags(report_no: str | None = None, bag_no: str | None = None) -> list[dict[str, Any]]:
    """逐袋列出实物当前领用人、库位和未完成环节。"""
    rows = list(store.rows("seal_register"))
    if report_no:
        rows = [row for row in rows if str(row.get("报告编号", "")) == str(report_no)]
    if bag_no:
        rows = [row for row in rows if str(row.get("附件袋号", "")) == str(bag_no)]
    return rows


# ---------------------------------------------------------------------------
# 代领登记查询
# ---------------------------------------------------------------------------

def pickup_by_no(pickup_no: str) -> dict[str, Any] | None:
    return next(
        (row for row in store.rows("proxy_pickup") if str(row.get("代领编号", "")) == str(pickup_no)),
        None,
    )


def invitation_recalled(invite_no: str) -> bool:
    """该邀请下的权限是否已经收回；收回后不得再从同一邀请发起新代领。"""
    return any(
        str(row.get("邀请编号", "")) == str(invite_no)
        and str(row.get("权限状态", "")) == "已收回"
        for row in store.rows("proxy_pickup")
    )


def pickup_for_bag(bag_no: str, report_no: str | None = None) -> dict[str, Any] | None:
    """找出该袋当前的代领登记（按授权范围匹配）。"""
    matches = [
        row for row in store.rows("proxy_pickup")
        if is_bag_authorized(row, bag_no)
        and (not report_no or str(row.get("授权报告", "")) == str(report_no))
    ]
    return max(matches, key=lambda row: int(row.get("id", 0)), default=None)


def validate_range(pickup_no: str, report_no: str, bag_no: str) -> str | None:
    """校验某次交回/审查是否仍沿原代领授权。"""
    pickup = pickup_by_no(pickup_no)
    if pickup is None:
        return f"custody_pickup_not_found_{pickup_no}"
    if str(pickup.get("授权报告", "")) != str(report_no):
        return f"custody_pickup_report_out_of_scope_{report_no}"
    if not is_bag_authorized(pickup, bag_no):
        return f"custody_pickup_bag_out_of_scope_{bag_no}"
    return None


# ---------------------------------------------------------------------------
# 交回凭据判定
# ---------------------------------------------------------------------------

def return_rows(bag_no: str, report_no: str | None = None) -> list[dict[str, Any]]:
    rows = [
        row for row in store.rows("pickup_return")
        if str(row.get("附件袋号", "")) == str(bag_no)
    ]
    if report_no:
        rows = [
            row for row in rows
            if (pickup_by_no(str(row.get("关联代领", ""))) or {}).get("授权报告") == report_no
            or str(row.get("关联代领", "")) == ""
        ]
    return rows


def physical_return_receipt(bag_no: str, report_no: str | None = None) -> dict[str, Any] | None:
    """可证明实物已经交还的凭据（质检可据此签署，但原库可能尚未核封签）。"""
    candidates: list[dict[str, Any]] = []
    for row in return_rows(bag_no, report_no):
        if not has_receiver_signature(row):
            continue
        mode = str(row.get("接收方式", ""))
        if mode in PHOTO_MODES or mode in UNSIGNED_MODES:
            continue
        if mode not in RECEIPT_MODES_PHYSICAL:
            continue
        if mode == "交接台双签":
            # 接收方是项目交接台的人；核封签后“保管方”会写回档案室原库，
            # 凭据本身仍以双签时的接收人判断。
            if "交接台" not in str(row.get("接收人", "")):
                continue
        if mode == "原库核封签回单" and str(row.get("原库核封签", "")) != "已核":
            continue
        if str(row.get("归还状态", row.get("status", ""))) in (
            "退回补正", "已退回", "作废", "不可采信"
        ):
            continue
        candidates.append(row)
    return max(candidates, key=lambda row: int(row.get("id", 0)), default=None)


def stamped_return_receipt(bag_no: str, report_no: str | None = None) -> dict[str, Any] | None:
    """可用于正式确认归档的凭据：原库核完封签并盖过签的实际交回单。"""
    candidates = [
        row for row in return_rows(bag_no, report_no)
        if has_receiver_signature(row)
        and str(row.get("原库核封签", "")) == "已核"
        and str(row.get("盖章回单", "")) == "是"
        and str(row.get("接收方式", "")) in RECEIPT_MODES_PHYSICAL
    ]
    return max(candidates, key=lambda row: int(row.get("id", 0)), default=None)


def actual_return_receipt(bag_no: str, entry: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """质量审查可采信的实际交回凭据，必须与本条审查的报告和袋号一致。"""
    report_no = str((entry or {}).get("审查对象", "")) or None
    receipt = physical_return_receipt(bag_no, report_no)
    if receipt is None:
        return None
    pickup_no = str(receipt.get("关联代领", ""))
    pickup = pickup_by_no(pickup_no)
    if pickup is None:
        return None
    if str(pickup.get("回执编号", "")) != str(receipt.get("回执编号", "")):
        return None
    scope_err = validate_range(pickup_no, report_no or str(pickup.get("授权报告", "")), bag_no)
    if scope_err:
        return None
    return receipt


def return_by_bag(bag_no: str) -> list[dict[str, Any]]:
    """按袋返回全部交回记录（含不能采信的照片/无签名申报）。"""
    return list(return_rows(bag_no))


def audit_bag(bag_no: str, report_no: str | None = None) -> dict[str, Any]:
    """逐袋核对实际领用人、库位、授权范围与可用交回凭据。"""
    seal = seal_row_for(bag_no, report_no)
    receipt = physical_return_receipt(bag_no, report_no)
    stamped = stamped_return_receipt(bag_no, report_no)
    authorized = [
        row.get("代领编号") for row in store.rows("proxy_pickup")
        if is_bag_authorized(row, bag_no)
        and (not report_no or str(row.get("授权报告", "")) == str(report_no))
    ]
    return {
        "附件袋号": bag_no,
        "报告编号": (seal or {}).get("报告编号", report_no or ""),
        "实际领用人": (seal or {}).get("实际领用人"),
        "实际库位": (seal or {}).get("实际库位"),
        "保管方": (seal or {}).get("保管方"),
        "待办环节": (seal or {}).get("待办环节"),
        "授权代领": authorized,
        "可用交回凭据": (receipt or {}).get("凭据编号"),
        "盖章交回单": (stamped or {}).get("凭据编号"),
        "交回记录": [
            {
                "凭据编号": row.get("凭据编号"),
                "接收方式": row.get("接收方式"),
                "接收人签名": row.get("接收人签名"),
                "采信": "是" if (receipt is not None and row.get("id") == receipt.get("id")) else "否",
            }
            for row in return_rows(bag_no, report_no)
        ],
    }
