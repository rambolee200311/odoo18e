from odoo import fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    internal_palletization_id = fields.Many2one('wd.internal.palletization', string='Internal Palletization', copy=False, index=True, ondelete='restrict')


class StockQuantPackage(models.Model):
    _inherit = 'stock.quant.package'

    internal_palletization_id = fields.Many2one('wd.internal.palletization', string='Internal Palletization', readonly=True, copy=False, index=True, ondelete='restrict')
