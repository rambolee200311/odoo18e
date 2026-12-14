# -*- coding: utf-8 -*-
{
    "name": "WD Stock Report",
    "summary": "Shared warehouse stock reports",
    "version": "18.0.1.2.0",
    "category": "Warehouse",
    "depends": ["blind_stock_count", "queue_job", "stock_barcode_lite", "wd_charge_pricing", "wd_project_profile", "worlddepot"],
    "pre_init_hook": "migrate_stock_report_xml_ids",
    "assets": {
        "web.assets_backend": [
            "wd_stock_report/static/src/js/storage_charge_report_line_expander.js",
            "wd_stock_report/static/src/xml/storage_charge_report_line_expander.xml",
        ],
    },
    "data": [
        "security/ir.model.access.csv",
        "data/virtual_pallet_sequence.xml",
        "views/stock_pallet_detail_report_views.xml",
        "views/general_stock_report_views.xml",
        "views/sunrise_stock_report_views.xml",
        "views/sunrise_inbound_pallet_summary_report_views.xml",
        "views/sunrise_outbound_pallet_summary_report_views.xml",
        "views/sunrise_location_occupancy_report_views.xml",
        "views/sunrise_monthly_category_pallet_report_views.xml",
        "views/storage_charge_report_views.xml",
        "views/fifo_storage_charge_report_views.xml",
        "views/direct_storage_charge_report_views.xml",
        "views/virtual_pallet_views.xml",
        "views/sunrise_report_menu.xml",
    ],
    "installable": True,
    "application": True,
    "license": "LGPL-3",
}
