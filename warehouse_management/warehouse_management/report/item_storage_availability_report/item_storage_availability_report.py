import frappe
from frappe import _


def execute(filters=None):
    filters = frappe._dict(filters or {})

    item_code = filters.get("item_code")

    if not item_code:
        frappe.throw(_("Please select an Item."))

    if not frappe.db.exists("Item", item_code):
        frappe.throw(_("Item does not exist."))

    return get_columns(), get_data(item_code, filters.get("warehouse"))


def get_columns():
    return [
        {
            "label": _("Storage Bin"),
            "fieldname": "storage_bin",
            "fieldtype": "Data",
            "width": 130,
        },
        {
            "label": _("Rack"),
            "fieldname": "rack",
            "fieldtype": "Data",
            "width": 130,
        },
        {
            "label": _("Warehouse"),
            "fieldname": "warehouse",
            "fieldtype": "Link",
            "options": "Warehouse",
            "width": 180,
        },
        {
            "label": _("Bin Qty"),
            "fieldname": "bin_quantity",
            "fieldtype": "Float",
            "width": 120,
        },
        {
            "label": _("Warehouse in Stock"),
            "fieldname": "warehouse_in_stock",
            "fieldtype": "Float",
            "width": 150,
        },
    ]


def get_data(item_code, warehouse=None):
    warehouses = None

    # Get selected warehouse and eligible related warehouses.
    if warehouse:
        if not frappe.db.exists("Warehouse", warehouse):
            frappe.throw(_("Warehouse does not exist."))

        warehouses = [warehouse]

        related_warehouses = frappe.get_all(
            "Warehouse",
            filters={
                "main_warehouse": warehouse,
                "include_in_transaction": 1,
            },
            pluck="name",
        )

        warehouses.extend(related_warehouses)

    # Get storage-bin records.
    storage_items = frappe.get_all(
        "Storage Bin Item",
        filters={
            "item": item_code,
            "parenttype": "Storage Bin",
            "parentfield": "items",
        },
        fields=["parent", "quantity"],
    )

    bin_names = list({row.parent for row in storage_items})

    # Get storage-bin details.
    bins = []

    if bin_names:
        bin_filters = {"name": ["in", bin_names]}

        if warehouses is not None:
            bin_filters["warehouse"] = ["in", warehouses]

        bins = frappe.get_all(
            "Storage Bin",
            filters=bin_filters,
            fields=["name", "bin_id", "rack", "warehouse"],
        )

    bin_map = {row.name: row for row in bins}

    # Get rack codes.
    rack_names = list({row.rack for row in bins if row.rack})

    rack_map = {}

    if rack_names:
        racks = frappe.get_all(
            "Rack",
            filters={"name": ["in", rack_names]},
            fields=["name", "rack_code"],
        )

        rack_map = {row.name: row.rack_code for row in racks}

    # Get ERPNext warehouse stock.
    stock_filters = {"item_code": item_code}

    if warehouses is not None:
        stock_filters["warehouse"] = ["in", warehouses]

    stock_rows = frappe.get_all(
        "Bin",
        filters=stock_filters,
        fields=["warehouse", "actual_qty"],
    )

    stock_map = {
        row.warehouse: row.actual_qty or 0
        for row in stock_rows
    }

    data = []
    reported_warehouses = set()

    # Build rows for storage bins.
    for storage in storage_items:
        storage_bin = bin_map.get(storage.parent)

        if not storage_bin:
            continue

        warehouse_name = storage_bin.warehouse

        data.append({
            "storage_bin": storage_bin.bin_id,
            "rack": rack_map.get(storage_bin.rack, ""),
            "warehouse": warehouse_name,
            "bin_quantity": storage.quantity or 0,
            "warehouse_in_stock": stock_map.get(warehouse_name, 0),
        })

        reported_warehouses.add(warehouse_name)

    # Include warehouses with stock but without storage-bin records.
    for stock in stock_rows:
        if stock.warehouse in reported_warehouses:
            continue

        data.append({
            "storage_bin": "",
            "rack": "",
            "warehouse": stock.warehouse,
            "bin_quantity": 0,
            "warehouse_in_stock": stock.actual_qty or 0,
        })

    return data
