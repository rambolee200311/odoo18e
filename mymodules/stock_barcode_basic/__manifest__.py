# -*- coding: utf-8 -*-
{
    "name": "Stock Barcode Basic",
    "summary": "Simple entry for regular receipt, delivery, and internal transfer scanning",
    "version": "18.0.1.0.0",
    "category": "Inventory/Inventory",
    "license": "LGPL-3",
    "depends": ["stock_barcode"],
    "data": [
        "views/stock_barcode_basic_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "stock_barcode_basic/static/src/js/basic_scan_action.js",
            "stock_barcode_basic/static/src/xml/basic_scan_action.xml",
            "stock_barcode_basic/static/src/scss/basic_scan.scss",
        ],
    },
    "application": True,
    "installable": True,
}
