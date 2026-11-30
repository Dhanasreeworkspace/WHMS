# Copyright (c) 2026, Rakonex and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import cint, flt
from frappe.utils.file_manager import get_file_path
from pathlib import Path


@frappe.whitelist(methods=["GET"])
def get_purchase_orders():
    """Return pending Purchase Orders for the logged-in user's warehouse."""

    employee = frappe.db.get_value(
        "Employee",
        {"user_id": frappe.session.user, "status": "Active"},
        "active_warehouse"
    )

    if not employee:
        frappe.throw(_("No active warehouse assigned to the logged-in user."))

    purchase_orders = frappe.get_list(
        "Purchase Order",
        filters={
            "status": ["in", ["To Receive and Bill", "To Receive"]],
            "set_warehouse": employee
        },
        fields=[
            "name",
            "supplier",
            "supplier_name",
            "per_received",
            "supplier_pack_list"
        ],
        limit_page_length=0
    )

    for po in purchase_orders:
        po.supplier_pack_list = bool(po.supplier_pack_list)

    frappe.response["data"] = purchase_orders


@frappe.whitelist(methods=["GET"])
def get_po_supplier_pack_list(purchase_order, download=0):
    """Return Supplier Pack List details or download the attachment."""

    po = frappe.get_doc("Purchase Order", purchase_order)
    po.check_permission("read")

    if not po.supplier_pack_list:
        return None

    file = frappe.db.get_value(
        "File",
        {
            "file_url": po.supplier_pack_list,
            "attached_to_doctype": "Purchase Order",
            "attached_to_name": po.name
        },
        ["name", "file_name", "file_url", "is_private"],
        as_dict=True
    )

    if not file:
        frappe.throw(_("Attached file not found."))

    if cint(download):
        file_path = Path(get_file_path(file.file_url))

        if not file_path.is_file():
            frappe.throw(_("Attached file not found."))

        frappe.local.response.filename = file.file_name
        frappe.local.response.filecontent = file_path.read_bytes()
        frappe.local.response.type = "download"
        return

    return {
        "purchase_order": po.name,
        "file_name": file.file_name,
        "is_private": bool(file.is_private),
        "file": file.name
    }


@frappe.whitelist(methods=["POST"])
def create_purchase_receipt_from_po():
    """Create and submit a Purchase Receipt from a Purchase Order."""

    data = frappe.local.request.get_json() or {}

    po_id = data.get("po_id")
    po = frappe.get_doc("Purchase Order", po_id)

    warehouse = po.set_warehouse

    # Find the Bay warehouse under the main warehouse.
    bay_warehouse = frappe.db.get_value(
        "Warehouse",
        {
            "main_warehouse": warehouse,
            "is_sub_warehouse": 1,
            "warehouse_type": "Bay",
            "disabled": 0,
        },
        "name",
    )

    if not bay_warehouse:
        frappe.throw(
            _("No Bay warehouse found for {0}.").format(warehouse)
        )

    pr = frappe.get_doc({
        "doctype": "Purchase Receipt",
        "supplier": po.supplier,
        "posting_date": frappe.utils.today(),
        "set_warehouse": bay_warehouse,
        "items": [],
    })

    for item in po.items:
        pending_qty = flt(item.qty) - flt(item.received_qty)

        if pending_qty <= 0:
            continue

        pr.append(
            "items",
            {
                "item_code": item.item_code,
                "qty": pending_qty,
                "received_qty": pending_qty,
                "uom": item.uom,
                "rate": item.rate,
                "purchase_order": po.name,
                "purchase_order_item": item.name,
                "warehouse": bay_warehouse,
            },
        )

    if not pr.items:
        frappe.throw(
            _("All items in Purchase Order {0} are already received.")
            .format(po.name)
        )

    pr.insert(ignore_permissions=True)
    pr.submit()

    return {
        "status": "success",
        "message": "Purchase Receipt created successfully.",
        "data": {
            "name": pr.name,
            "doctype": "Purchase Receipt",
            "docstatus": pr.docstatus,
        },
    }