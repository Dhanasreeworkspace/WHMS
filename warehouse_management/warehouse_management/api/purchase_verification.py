import frappe
from frappe import _
from frappe.utils import flt


@frappe.whitelist(methods=["GET"])
def get_purchase_receipts(warehouse):
    """Return submitted Purchase Receipts pending verification for the given warehouse."""

    warehouses = [warehouse] + frappe.get_all(
        "Warehouse",
        filters={
            "main_warehouse": warehouse,
            "is_sub_warehouse": 1,
            "warehouse_type": "Bay",
            "disabled": 0,
        },
        pluck="name",
    )

    pr_items = frappe.get_all(
        "Purchase Receipt Item",
        filters={
            "warehouse": ["in", warehouses],
            "docstatus": 1,
        },
        fields=["parent", "purchase_order"],
    )

    if not pr_items:
        return {"data": []}

    pr_names = list({row.parent for row in pr_items})

    po_map = {
        row.parent: row.purchase_order
        for row in pr_items
        if row.purchase_order
    }

    purchase_receipts = frappe.get_list(
        "Purchase Receipt",
        filters={
            "name": ["in", pr_names],
            "docstatus": 1,
        },
        fields=[
            "name",
            "supplier",
            "supplier_name",
            "posting_date",
        ],
        order_by="creation desc",
        limit_page_length=0,
    )

    if not purchase_receipts:
        return {"data": []}

    sqcs = frappe.get_all(
        "Stock Quality Check",
        filters={
            "purchase_receipt": ["in", [pr.name for pr in purchase_receipts]],
            "docstatus": ["<", 2],
        },
        fields=["name", "purchase_receipt", "docstatus"],
    )

    sqc_map = {row.purchase_receipt: row for row in sqcs}

    return {
        "data": [
            {
                "purchase_receipt": pr.name,
                "purchase_order": po_map.get(pr.name),
                "supplier": pr.supplier,
                "stock_quality_check": (
                    sqc_map[pr.name].name
                    if pr.name in sqc_map
                    else None
                ),
                "status": (
                    "In Progress"
                    if pr.name in sqc_map
                    else "To Start"
                ),
            }
            for pr in purchase_receipts
            if (
                pr.name not in sqc_map
                or sqc_map[pr.name].docstatus == 0
            )
        ]
    }


@frappe.whitelist(methods=["GET"])
def get_purchase_receipt_items(purchase_receipt, item_code=None, barcode=None):
    """Return Purchase Receipt items with verification quantities and first barcode."""

    pr = frappe.get_doc("Purchase Receipt", purchase_receipt)

    if barcode:
        item_code = frappe.db.get_value(
            "Item Barcode",
            {"barcode": barcode},
            "parent",
        )

        if not item_code:
            frappe.throw(_("Item not found for barcode {0}.").format(barcode))

    stock_quality_check = frappe.db.get_value(
        "Stock Quality Check",
        {
            "purchase_receipt": pr.name,
            "docstatus": ["<", 2],
        },
        "name",
    )

    items = [
        row for row in pr.items
        if not item_code or row.item_code == item_code
    ]

    barcodes = frappe.get_all(
        "Item Barcode",
        filters={
            "parent": ["in", [row.item_code for row in items]],
            "parenttype": "Item",
            "idx": 1,
        },
        fields=["parent", "barcode"],
    ) if items else []

    barcode_map = {
        row.parent: row.barcode
        for row in barcodes
    }

    # Get verification quantities from Stock Quality Check.
    quality_items = frappe.get_all(
        "Stock Quality Check Item",
        filters={
            "parent": stock_quality_check,
            "parenttype": "Stock Quality Check",
            "parentfield": "items",
        },
        fields=["item", "qc_passed_qty", "flagged_qty"],
    ) if stock_quality_check else []

    quality_map = {row.item: row for row in quality_items}

    return {
        "purchase_receipt": pr.name,
        "purchase_order": pr.items[0].purchase_order if pr.items else None,
        "stock_quality_check": stock_quality_check,
        "items": [
            {
                "item_code": row.item_code,
                "item_name": row.item_name,
                "barcode": barcode_map.get(row.item_code),
                "qty": row.qty,
                "verified_qty": row.verified_quantity or 0,
                "qc_passed_qty": flt(
                    quality_map[row.item_code].qc_passed_qty
                ) if row.item_code in quality_map else 0,

                "flagged_qty": flt(
                    quality_map[row.item_code].flagged_qty
                ) if row.item_code in quality_map else 0,
                "uom": row.uom,
            }
            for row in items
        ],
    }


@frappe.whitelist(methods=["POST"])
def verify_purchase_receipt_item(data=None):
    """Create or update draft Stock Quality Check for Purchase Receipt verification."""

    data = frappe.parse_json(data) if data else frappe.form_dict

    purchase_receipt = data.get("purchase_receipt")
    item_code = data.get("item_code")
    barcode = data.get("barcode")
    qc_passed_qty = flt(data.get("qc_passed_qty"))
    flagged_qty = flt(data.get("flagged_qty"))

    if barcode:
        item_code = frappe.db.get_value(
            "Item Barcode",
            {"barcode": barcode},
            "parent",
        )

        if not item_code:
            frappe.throw(
                _("Item not found for barcode {0}.").format(barcode)
            )

    pr = frappe.get_doc("Purchase Receipt", purchase_receipt)

    pr_item = next(
        (row for row in pr.items if row.item_code == item_code),
        None,
    )

    if not pr_item:
        frappe.throw(
            _("Item {0} is not present in Purchase Receipt {1}.").format(
                item_code, pr.name
            )
        )

    # Get existing Stock Quality Check.
    sqc_name = frappe.db.get_value(
        "Stock Quality Check",
        {
            "purchase_receipt": pr.name,
            "docstatus": ["<", 2],
        },
        "name",
    )

    if sqc_name:
        sqc = frappe.get_doc("Stock Quality Check", sqc_name)

        if sqc.docstatus != 0:
            frappe.throw(_("Purchase Receipt verification is already completed."))
    else:
        sqc = frappe.new_doc("Stock Quality Check")
        sqc.purchase_receipt = pr.name
        sqc.warehouse = pr_item.warehouse

    # Find existing verification row.
    sqc_item = next(
        (row for row in sqc.items if row.item == item_code),
        None,
    )

    current_passed = flt(sqc_item.qc_passed_qty) if sqc_item else 0
    current_flagged = flt(sqc_item.flagged_qty) if sqc_item else 0

    new_passed = current_passed + qc_passed_qty
    new_flagged = current_flagged + flagged_qty
    new_verified = new_passed + new_flagged

    if new_verified > flt(pr_item.qty):
        frappe.throw(
            _("Verification quantity exceeds expected quantity for Item {0}.").format(
                item_code
            )
        )

    if sqc_item:
        sqc_item.qc_passed_qty = new_passed
        sqc_item.flagged_qty = new_flagged
        sqc_item.verified_qty = new_verified
    else:
        sqc.append(
            "items",
            {
                "item": item_code,
                "verified_qty": new_verified,
                "qc_passed_qty": new_passed,
                "flagged_qty": new_flagged,
                "racked_qty": 0,
                "uom": pr_item.uom,
            },
        )

    # Update SQC totals.
    sqc.total_verified = sum(
        flt(row.verified_qty) for row in sqc.items
    )

    sqc.total_qc_passed = sum(
        flt(row.qc_passed_qty) for row in sqc.items
    )

    if sqc.is_new():
        sqc.insert(ignore_permissions=True)
    else:
        sqc.save(ignore_permissions=True)

    # Update Purchase Receipt verified quantity.
    frappe.db.set_value(
        "Purchase Receipt Item",
        pr_item.name,
        "verified_quantity",
        new_verified,
        update_modified=False,
    )

    return {
        "purchase_receipt": pr.name,
        "stock_quality_check": sqc.name,
        "item_code": item_code,
        "expected_qty": pr_item.qty,
        "verified_qty": new_verified,
        "qc_passed_qty": new_passed,
        "flagged_qty": new_flagged,
    }


@frappe.whitelist(methods=["POST"])
def complete_purchase_verification(data=None):
    """Complete Purchase Receipt verification and submit Stock Quality Check."""

    data = frappe.parse_json(data) if data else frappe.form_dict

    purchase_receipt = data.get("purchase_receipt")
    pr = frappe.get_doc("Purchase Receipt", purchase_receipt)

    sqc_name = frappe.db.get_value(
        "Stock Quality Check",
        {
            "purchase_receipt": pr.name,
            "docstatus": 0,
        },
        "name",
    )

    if not sqc_name:
        frappe.throw(
            _("No draft Stock Quality Check found for Purchase Receipt {0}.").format(
                pr.name
            )
        )

    sqc = frappe.get_doc("Stock Quality Check", sqc_name)

    # Validate all Purchase Receipt items are verified.
    for pr_item in pr.items:
        sqc_item = next(
            (row for row in sqc.items if row.item == pr_item.item_code),
            None,
        )

        if not sqc_item:
            frappe.throw(
                _("Item {0} has not been verified.").format(pr_item.item_code)
            )

        verified_qty = flt(sqc_item.verified_qty)

        if verified_qty != flt(pr_item.qty):
            frappe.throw(
                _("Verification is incomplete for Item {0}. Expected {1}, Verified {2}.").format(
                    pr_item.item_code,
                    pr_item.qty,
                    verified_qty,
                )
            )

    sqc.submit()

    return {
        "purchase_receipt": pr.name,
        "stock_quality_check": sqc.name,
        "docstatus": sqc.docstatus,
    }