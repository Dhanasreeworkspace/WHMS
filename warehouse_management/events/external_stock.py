import frappe

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from frappe.utils import flt, now_datetime
from erpnext.stock.utils import get_stock_balance

from warehouse_management.events.external_purchase_order import execute_external_erp


BATCH_SIZE = 100


def fetch_external_erp_records(model, domain, fields):
    """Fetch External ERP records with pagination."""

    records = []
    offset = 0

    while True:
        batch = execute_external_erp(
            model,
            "search_read",
            domain=domain,
            options={
                "fields": fields,
                "limit": BATCH_SIZE,
                "offset": offset,
                "order": "id asc",
            },
        )

        records.extend(batch)

        if len(batch) < BATCH_SIZE:
            break

        offset += BATCH_SIZE

    return records


def get_changed_products():
    """Get products with completed stock movements in the last 24 hours."""

    now = datetime.now(timezone.utc)
    from_date = now - timedelta(hours=24)

    movements = fetch_external_erp_records(
        "stock.move.line",
        [
            ["state", "=", "done"],
            ["date", ">=", from_date.strftime("%Y-%m-%d %H:%M:%S")],
            ["date", "<=", now.strftime("%Y-%m-%d %H:%M:%S")],
        ],
        ["product_id"],
    )

    product_ids = {
        row["product_id"][0]
        for row in movements
        if row.get("product_id")
    }

    return list(product_ids), len(movements)


def get_product_details(product_ids):
    """Get product details from External ERP."""

    products = {}

    for i in range(0, len(product_ids), BATCH_SIZE):
        records = fetch_external_erp_records(
            "product.product",
            [["id", "in", product_ids[i:i + BATCH_SIZE]]],
            ["id", "default_code", "name", "uom_id"],
        )

        for row in records:
            if row.get("default_code"):
                products[row["id"]] = row

    return products


def get_stock_quantities(product_ids):
    """Get current stock quantities from External ERP."""

    records = []

    for i in range(0, len(product_ids), BATCH_SIZE):
        records.extend(
            fetch_external_erp_records(
                "stock.quant",
                [
                    ["product_id", "in", product_ids[i:i + BATCH_SIZE]],
                    ["location_id.usage", "=", "internal"],
                ],
                ["product_id", "location_id", "quantity"],
            )
        )

    return records


def get_warehouse_mapping():
    """Map External ERP stock locations to ERPNext warehouses."""

    erp_warehouses = frappe.get_all(
        "Warehouse",
        filters={
            "is_group": 0,
            "disabled": 0,
        },
        fields=["name", "external_wh_id"],
    )

    erp_map = {
        str(row.external_wh_id).strip(): row.name
        for row in erp_warehouses
        if row.external_wh_id
    }

    external_warehouses = fetch_external_erp_records(
        "stock.warehouse",
        [],
        ["code", "lot_stock_id"],
    )

    locations = fetch_external_erp_records(
        "stock.location",
        [],
        ["id", "location_id"],
    )

    parents = {
        row["id"]: row["location_id"][0] if row.get("location_id") else None
        for row in locations
    }

    roots = {}

    for warehouse in external_warehouses:
        code = warehouse.get("code")
        stock_location = warehouse.get("lot_stock_id")

        if code and stock_location:
            erp_warehouse = erp_map.get(str(code).strip())

            if erp_warehouse:
                roots[stock_location[0]] = erp_warehouse

    location_map = {}

    for location_id in parents:
        current = location_id
        visited = set()

        while current and current not in visited:
            visited.add(current)

            if current in roots:
                location_map[location_id] = roots[current]
                break

            current = parents.get(current)

    return location_map


def get_or_create_stock_item(product):
    """Get existing Item or create Item and UOM if missing."""

    item_code = product["default_code"].strip()

    if frappe.db.exists("Item", item_code):
        return frappe.get_doc("Item", item_code)

    uom_data = product.get("uom_id")
    uom = uom_data[1].strip() if uom_data else "PCS"

    if not frappe.db.exists("UOM", uom):
        frappe.get_doc({
            "doctype": "UOM",
            "uom_name": uom,
        }).insert(ignore_permissions=True)

    item = frappe.get_doc({
        "doctype": "Item",
        "item_code": item_code,
        "item_name": product.get("name"),
        "item_group": "Products",
        "stock_uom": uom,
        "is_stock_item": 1,
    })

    item.insert(ignore_permissions=True)

    return item


@frappe.whitelist(methods=["POST"])
def sync_external_stock():
    """Synchronize External ERP stock changes from the last 24 hours."""

    company = frappe.defaults.get_user_default("Company")

    result = {
        "movements": 0,
        "changed_products": 0,
        "created_items": [],
        "stock_reconciliations": [],
        "skipped": [],
        "failed": [],
    }

    # Get changed products
    product_ids, movement_count = get_changed_products()

    result["movements"] = movement_count
    result["changed_products"] = len(product_ids)

    if not product_ids:
        return result

    products = get_product_details(product_ids)
    quants = get_stock_quantities(product_ids)
    location_map = get_warehouse_mapping()

    # Aggregate stock quantities
    balances = defaultdict(lambda: defaultdict(float))

    for quant in quants:
        if not quant.get("product_id") or not quant.get("location_id"):
            continue

        product_id = quant["product_id"][0]
        location_id = quant["location_id"][0]
        warehouse = location_map.get(location_id)

        if warehouse:
            balances[product_id][warehouse] += flt(
                quant.get("quantity")
            )

    reconciliation_items = []

    # Fetch existing Items
    item_codes = list({
        product["default_code"].strip()
        for product in products.values()
    })

    existing_items = {
        row.name: row
        for row in frappe.get_all(
            "Item",
            filters={"name": ["in", item_codes]},
            fields=[
                "name",
                "is_stock_item",
                "has_serial_no",
                "has_batch_no"
            ]
        )
    }

    # Fetch existing Axanta stock balances
    axanta_sync_enabled = frappe.db.exists(
        "DocType", "Axanta Stock Balance Sync"
    )

    existing_balances = {}

    if axanta_sync_enabled:
        existing_balances = {
            (row.item, row.warehouse): row.name
            for row in frappe.get_all(
                "Axanta Stock Balance Sync",
                filters={"item": ["in", item_codes]},
                fields=["name", "item", "warehouse"]
            )
        }

    # Prepare reconciliation items
    for product_id in product_ids:
        product = products.get(product_id)

        if not product:
            result["skipped"].append({
                "product_id": product_id,
                "reason": "SKU not found",
            })
            continue

        item_code = product["default_code"].strip()

        product_balances = balances.get(product_id)

        if not product_balances:
            result["skipped"].append({
                "item_code": item_code,
                "reason": "No mapped stock balance",
            })
            continue

        try:
            item = existing_items.get(item_code)

            if not item:
                item = get_or_create_stock_item(product)
                item_code = item.name

                existing_items[item_code] = item
                result["created_items"].append(item_code)

            if not item.is_stock_item:
                result["skipped"].append({
                    "item_code": item_code,
                    "reason": "Not a stock item",
                })
                continue

            if item.has_serial_no or item.has_batch_no:
                result["skipped"].append({
                    "item_code": item_code,
                    "reason": "Serial/batch item",
                })
                continue

            for warehouse, external_qty in product_balances.items():
                if axanta_sync_enabled:
                    save_axanta_stock_balance(
                        item_code=item_code,
                        sku=str(product_id),
                        warehouse=warehouse,
                        system_qty=external_qty,
                        existing_balances=existing_balances
                    )

                # Skip negative quantities
                if external_qty < 0:
                    result["skipped"].append({
                        "item_code": item_code,
                        "warehouse": warehouse,
                        "reason": "Negative stock quantity",
                    })

                    frappe.log_error(
                        title="External ERP Stock Sync - Negative Quantity",
                        message=(
                            f"Item: {item_code}\n"
                            f"Warehouse: {warehouse}\n"
                            f"External ERP Quantity: {external_qty}"
                        ),
                    )
                    continue

                erp_qty = flt(get_stock_balance(item_code, warehouse))

                # Skip unchanged quantities
                if erp_qty == external_qty:
                    continue

                reconciliation_items.append({
                    "item_code": item_code,
                    "warehouse": warehouse,
                    "qty": external_qty,
                    "valuation_rate": 0,
                    "allow_zero_valuation_rate": 1,
                })

        except Exception:
            error = frappe.get_traceback()

            result["failed"].append({
                "item_code": item_code,
                "reason": error,
            })

            frappe.log_error(
                title="External ERP Stock Sync - Item Processing Failed",
                message=f"Item: {item_code}\n\n{error}",
            )

    # Create Stock Reconciliations
    for i in range(0, len(reconciliation_items), BATCH_SIZE):
        batch = reconciliation_items[i:i + BATCH_SIZE]

        try:
            doc = frappe.get_doc({
                "doctype": "Stock Reconciliation",
                "company": company,
                "purpose": "Stock Reconciliation",
                "items": batch,
            })

            doc.insert(ignore_permissions=True)
            doc.submit()
            frappe.db.commit()

            result["stock_reconciliations"].append(doc.name)

        except Exception:
            error = frappe.get_traceback()
            frappe.db.rollback()

            result["failed"].append({
                "items": [row["item_code"] for row in batch],
                "reason": error,
            })

            frappe.log_error(
                title="External ERP Stock Sync - Stock Reconciliation Failed",
                message=(
                    f"Items: {[row['item_code'] for row in batch]}\n\n"
                    f"{error}"
                ),
            )

    result["reconciliation_items"] = len(reconciliation_items)
    result["created_count"] = len(result["stock_reconciliations"])
    result["skipped_count"] = len(result["skipped"])
    result["failed_count"] = len(result["failed"])

    return result


def scheduled_external_stock_sync():
    """Daily scheduled stock synchronization."""

    return sync_external_stock()


def save_axanta_stock_balance(item_code, sku, warehouse, system_qty, existing_balances):
    key = (item_code, warehouse)
    balance_name = existing_balances.get(key)

    values = {
        "sku": sku,
        "system_qty": system_qty,
        "last_sync": now_datetime()
    }

    if balance_name:
        frappe.db.set_value(
            "Axanta Stock Balance Sync",
            balance_name,
            values
        )
    else:
        doc = frappe.get_doc({
            "doctype": "Axanta Stock Balance Sync",
            "item": item_code,
            "warehouse": warehouse,
            **values
        }).insert(ignore_permissions=True)

        existing_balances[key] = doc.name
