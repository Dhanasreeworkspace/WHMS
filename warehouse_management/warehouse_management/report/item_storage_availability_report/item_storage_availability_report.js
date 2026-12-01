frappe.query_reports["Item Storage Availability Report"] = {
    filters: [
        {
            fieldname: "item_code",
            label: __("Item"),
            fieldtype: "Link",
            options: "Item",
            reqd: 1
        },
        {
            fieldname: "warehouse",
            label: __("Warehouse"),
            fieldtype: "Link",
            options: "Warehouse",
            reqd: 1,
            get_query: function () {
                return {
                    filters: {
                        warehouse_type: "Storage"
                    }
                };
            }   
        }
    ]
};