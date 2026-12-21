{
    'name': 'WD Internal Palletization',
    'version': '18.0.1.0.0',
    'category': 'Warehouse',
    'summary': 'Backend services and records for internal palletization',
    'depends': ['wd_barcode_lite_core', 'stock_barcode_lite', 'wd_warehouse_value_add'],
    'data': [
        'security/ir.model.access.csv',
        'data/ir_sequence.xml',
        'views/internal_palletization_views.xml',
    ],
    'installable': True,
    'application': True,
    'license': 'LGPL-3',
}
