from uuid import uuid4

import frappe

from frappe import _
from frappe.utils import cint, now_datetime

from warehouse_management.events.external_purchase_order import (
    execute_external_erp,
)


BATCH_SIZE = 1000
TOTAL_LIMIT = 25000
ITEM_GROUP = "Products"

CACHE_EXPIRY = 86400


def get_import_cache_key(import_id):
    return f"external_item_import:{import_id}"


def update_import_status(import_id, data):
    frappe.cache().set_value(
        get_import_cache_key(import_id),
        data,
        expires_in_sec=CACHE_EXPIRY,
    )


def get_import_status(import_id):
    return frappe.cache().get_value(
        get_import_cache_key(import_id)
    )


@frappe.whitelist(methods=["POST"])
def start_external_item_import():
    """Enqueue the External ERP Item import."""

    import_id = str(uuid4())

    status = {
        "import_id": import_id,
        "user": frappe.session.user,
        "status": "queued",
        "total": TOTAL_LIMIT,
        "processed": 0,
        "created_count": 0,
        "skipped_count": 0,
        "failed_count": 0,
        "created": [],
        "failed": [],
    }

    update_import_status(import_id, status)

    try:
        frappe.enqueue(
            "warehouse_management.events.external_item.import_external_items",
            queue="long",
            timeout=3600,
            job_name=f"External Item Import {import_id}",
            enqueue_after_commit=True,
            import_id=import_id,
        )

    except Exception:
        status["status"] = "failed"
        status["error"] = _("Unable to start the Item import.")

        update_import_status(import_id, status)

        frappe.log_error(
            title="External Item Import - Enqueue Error",
            message=frappe.get_traceback(),
        )

        frappe.throw(status["error"])

    return {
        "import_id": import_id,
        "status": "queued",
    }


@frappe.whitelist()
def get_external_item_import_status(import_id):
    """Return the progress and result of an Item import."""

    status = get_import_status(import_id)

    if not status:
        frappe.throw(_("Import session not found or expired."))

    if status.get("user") != frappe.session.user:
        frappe.throw(_("You are not authorized to access this import."))

    return status


def import_external_items(import_id):
    """Fetch and import the latest 5000 products from External ERP."""

    status = get_import_status(import_id)

    if not status:
        return

    status["status"] = "running"
    status["started_at"] = str(now_datetime())

    update_import_status(import_id, status)

    try:
        # --------------------------------------------------
        # Validate Item Group
        # --------------------------------------------------

        if not frappe.db.exists("Item Group", ITEM_GROUP):
            frappe.throw(
                _("Item Group {0} does not exist.").format(ITEM_GROUP)
            )

        # --------------------------------------------------
        # Fetch Existing Item Codes
        # --------------------------------------------------

        existing_item_codes = set(
            frappe.get_all(
                "Item",
                pluck="item_code",
            )
        )

        # --------------------------------------------------
        # Fetch Products in Batches
        # --------------------------------------------------

        offset = 0
        processed = 0

        while offset < TOTAL_LIMIT:

            batch_limit = min(
                BATCH_SIZE,
                TOTAL_LIMIT - offset,
            )

            products = execute_external_erp(
                "product.product",
                "search_read",
                domain=[],
                options={
                    "fields": [
                        "id",
                        "name",
                        "default_code",
                        "uom_id",
                        "barcode",
                    ],
                    "limit": batch_limit,
                    "offset": offset,
                    "order": "create_date desc, id desc",
                },
            )

            if not products:
                break

            # --------------------------------------------------
            # Process Products
            # --------------------------------------------------

            for index, product in enumerate(products):

                product_name = product.get("name")
                item_code = product.get("default_code")

                try:
                    if not item_code:
                        frappe.throw(
                            _("Product Code is missing for {0}.").format(
                                product_name or product.get("id")
                            )
                        )

                    item_code = str(item_code).strip()

                    if not item_code:
                        frappe.throw(
                            _("Product Code is empty.")
                        )

                    # Check existing Item Codes
                    if item_code in existing_item_codes:
                        status["skipped_count"] += 1
                        processed += 1
                        continue

                    # ------------------------------------------
                    # Validate Product Name
                    # ------------------------------------------

                    if not product_name:
                        frappe.throw(
                            _("Product Name is missing for {0}.").format(
                                item_code
                            )
                        )

                    # ------------------------------------------
                    # Validate UOM
                    # ------------------------------------------

                    uom_data = product.get("uom_id")

                    if not uom_data:
                        frappe.throw(
                            _("UOM is missing for Item {0}.").format(
                                item_code
                            )
                        )

                    uom = uom_data[1].strip()

                    if not frappe.db.exists("UOM", uom):
                        frappe.throw(
                            _("UOM {0} does not exist in ERPNext.").format(
                                uom
                            )
                        )

                    # ------------------------------------------
                    # Create Item
                    # ------------------------------------------

                    item_data = {
                        "doctype": "Item",
                        "item_code": item_code,
                        "item_name": product_name,
                        "item_group": ITEM_GROUP,
                        "stock_uom": uom,
                        "is_stock_item": 1,
                        "is_purchase_item": 1,
                    }

                    barcode = product.get("barcode")

                    if barcode:
                        item_data["barcodes"] = [
                            {
                                "barcode": str(barcode).strip()
                            }
                        ]

                    savepoint = f"external_item_{offset + index}"

                    frappe.db.savepoint(savepoint)

                    try:
                        item = frappe.get_doc(item_data)
                        item.insert()

                    except Exception:
                        frappe.db.rollback(save_point=savepoint)
                        raise

                    # Add newly created Item Code to the set
                    existing_item_codes.add(item_code)

                    status["created_count"] += 1

                    # Keep a limited list for the frontend
                    if len(status["created"]) < 100:
                        status["created"].append({
                            "item_code": item.name,
                            "item_name": item.item_name,
                        })

                    processed += 1

                except Exception as e:

                    status["failed_count"] += 1

                    if len(status["failed"]) < 200:
                        status["failed"].append({
                            "product": product_name or item_code or str(
                                product.get("id")
                            ),
                            "reason": str(e),
                        })

                    processed += 1

            # --------------------------------------------------
            # Update Progress After Each Batch
            # --------------------------------------------------

            offset += len(products)

            status["processed"] = processed

            update_import_status(import_id, status)

            # Commit successfully created Items in this batch
            frappe.db.commit()

            if len(products) < batch_limit:
                break

        # --------------------------------------------------
        # Import Completed
        # --------------------------------------------------

        status["status"] = "completed"
        status["processed"] = processed
        status["completed_at"] = str(now_datetime())

        update_import_status(import_id, status)

    except Exception:

        frappe.db.rollback()

        status["status"] = "failed"
        status["error"] = str(frappe.get_traceback())

        update_import_status(import_id, status)

        frappe.log_error(
            title="External Item Import Error",
            message=frappe.get_traceback(),
        )

    finally:
        frappe.db.commit()