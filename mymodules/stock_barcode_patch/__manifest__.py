# -*- coding: utf-8 -*-
{
    "name": "Stock Barcode Patch",
    "summary": "Adds duplicate serial number scanning check in barcode picking",
    "description": """
This module adds a check to prevent duplicate serial number scanning during the outbound barcode scanning process.
    """,
    "author": "Custom",
    "category": "Warehouse",
    "version": "18.0.1.0.0",
    "depends": ["stock_barcode", "project_stock"],
    "data": [],
    "assets": {
        "web.assets_backend": [
            "stock_barcode_patch/static/src/js/barcode_kanban_patch.js",
            "stock_barcode_patch/static/src/js/grouped_line_patch.js",
            "stock_barcode_patch/static/src/js/barcode_picking_model_patch.js",
            "stock_barcode_patch/static/src/js/barcode_location_validation_patch.js",
            "stock_barcode_patch/static/src/js/pytes_aggregate_serial_patch.js",
            "stock_barcode_patch/static/src/js/chatter_bottom.js",
            # "stock_barcode_patch/static/src/js/sn_duplicate_check_patch.js",
            "stock_barcode_patch/static/src/scss/barcode_overdone.scss",
            "stock_barcode_patch/static/src/scss/chatter_bottom.scss",
        ],
    },
    "license": "LGPL-3",
    "application": False,
    "installable": True,
}
