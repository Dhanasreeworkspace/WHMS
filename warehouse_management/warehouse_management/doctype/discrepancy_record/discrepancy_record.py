# Copyright (c) 2026, Rakonex and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt
from frappe.model.document import Document
from frappe.utils.file_manager import save_file
from warehouse_management.utils import get_warehouse_managers


class DiscrepancyRecord(Document):
    pass


@frappe.whitelist()
def create_discrepancy_record():
    """
    Create a Discrepancy Record from Picking or Packing.
    """

    data = frappe.form_dict

    discrepancy_process = data.get("discrepancy_process")
    discrepancy_type = data.get("discrepancy_type")
    priority = data.get("priority")
    item_code = data.get("item_code")
    affected_qty = data.get("affected_qty")
    uom = data.get("uom")
    warehouse = data.get("warehouse")

    rack = data.get("rack")
    bin = data.get("bin")
    box = data.get("box")

    remarks = data.get("remarks")
    photo = data.get("photo")

    if rack:
        rack_warehouse = frappe.db.get_value("Rack", rack, "warehouse")

        if rack_warehouse != warehouse:
            frappe.throw(
                _("Rack {0} belongs to warehouse {1}, not {2}.").format(
                    rack, rack_warehouse, warehouse
                )
            )

    if bin:
        bin_warehouse = frappe.db.get_value("Storage Bin", bin, "warehouse")

        if bin_warehouse != warehouse:
            frappe.throw(
                _("Storage Bin {0} belongs to warehouse {1}, not {2}.").format(
                    bin, bin_warehouse, warehouse
                )
            )

    doc = frappe.new_doc("Discrepancy Record")

    doc.discrepancy_process = discrepancy_process
    doc.discrepancy_type = discrepancy_type
    doc.priority = priority

    doc.item_code = item_code
    doc.affected_qty = flt(affected_qty)
    doc.uom = uom
    doc.warehouse = warehouse
    doc.rack = rack
    doc.bin = bin
    doc.box = box

    doc.remarks = remarks
    doc.photo = photo

    doc.insert()

    doc.image_1 = save_discrepancy_image("image_1", doc.name)
    doc.image_2 = save_discrepancy_image("image_2", doc.name)
    doc.image_3 = save_discrepancy_image("image_3", doc.name)

    doc.save()

    managers = notify_warehouse_managers(doc)

    return {
        "status": "success",
        "message": "Discrepancy Record created successfully",
        "data": doc.name,
        "managers": managers,
    }


def save_discrepancy_image(fieldname, docname):
    file = frappe.request.files.get(fieldname)

    if not file:
        return None

    file_doc = save_file(
        file.filename,
        file.stream.read(),
        "Discrepancy Record",
        docname,
        is_private=1
    )

    return file_doc.file_url


def notify_warehouse_managers(discrepancy):
    managers = get_warehouse_managers(discrepancy.warehouse)

    if not managers:
        frappe.log_error(
            title="Warehouse Manager Not Found",
            message=(
                f"No Warehouse Manager found for warehouse "
                f"{discrepancy.warehouse}. "
                f"Discrepancy: {discrepancy.name}"
            ),
        )
        return []

    for manager in managers:
        frappe.get_doc(
            {
                "doctype": "Notification Log",
                "for_user": manager,
                "type": "Alert",
                "document_type": "Discrepancy Record",
                "document_name": discrepancy.name,
                "subject": (
                    f"{discrepancy.discrepancy_process} Discrepancy - "
                    f"{discrepancy.discrepancy_type}"
                ),
                "email_content": (
                    f"Item: {discrepancy.item_code}<br>"
                    f"Quantity: {discrepancy.affected_qty} "
                    f"{discrepancy.uom or ''}"
                ),
            }
        ).insert(ignore_permissions=True)

    return managers