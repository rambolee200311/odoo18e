# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class VasTransportPalletBatch(models.Model):
    _name = 'wd.vas.transport.pallet.batch'
    _description = 'Pallet Batch'
    _order = 'id desc'

    name = fields.Char(string='Batch Number', required=True, readonly=True, copy=False, default='New')
    pallet_type = fields.Selection([('transport', 'Transport Pallet'), ('internal', 'Internal Pallet')], string='Pallet Type', required=True, readonly=True, copy=False, index=True, default='transport')
    pallet_quantity = fields.Integer(string='Pallet Quantity', required=True, default=1, copy=False)
    state = fields.Selection([('created', 'Created'), ('printed', 'Printed')], string='Status', required=True, default='created', readonly=True, copy=False, index=True)
    transport_pallet_lines = fields.One2many('stock.quant.package', 'vas_transport_pallet_batch_id', string='Pallet Codes', readonly=True, copy=False)
    printed_by_id = fields.Many2one('res.users', string='Printed By', readonly=True, copy=False, ondelete='restrict')
    printed_at = fields.Datetime(string='Printed At', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        sequence = self.env['ir.sequence']
        package_model = self.env['stock.quant.package']
        for vals in vals_list:
            if vals.get('pallet_quantity', 1) <= 0:
                raise ValidationError(_('Pallet quantity must be greater than zero.'))
            vals['pallet_type'] = vals.get('pallet_type') or self.env.context.get('default_pallet_type') or 'transport'
            if vals.get('name', 'New') == 'New':
                sequence_code = 'wd.internal.pallet.batch' if vals['pallet_type'] == 'internal' else 'wd.vas.transport.pallet.batch'
                vals['name'] = sequence.next_by_code(sequence_code) or 'New'
        records = super().create(vals_list)
        for rec in records:
            values_list = []
            for number in range(rec.pallet_quantity):
                sequence_code = 'wd.internal.pallet' if rec.pallet_type == 'internal' else 'wd.vas.transport.pallet'
                barcode = sequence.next_by_code(sequence_code)
                if not barcode:
                    raise UserError(_('Pallet code sequence is not configured.'))
                values_list.append({'name': barcode, 'barcode': barcode, 'reference': rec.name, 'is_vas_transport_pallet': rec.pallet_type == 'transport', 'vas_transport_pallet_state': 'available' if rec.pallet_type == 'transport' else False, 'vas_transport_pallet_batch_id': rec.id})
            package_model.create(values_list)
        return records

    def write(self, vals):
        for rec in self:
            if 'pallet_quantity' in vals and vals['pallet_quantity'] != rec.pallet_quantity:
                raise UserError(_('Pallet quantity cannot be changed after pallet codes are created.'))
        return super().write(vals)

    def action_print_transport_pallet_labels(self):
        packages = self.env['stock.quant.package']
        for rec in self:
            if not rec.transport_pallet_lines:
                raise UserError(_('Create pallet codes before printing labels.'))
            packages |= rec.transport_pallet_lines
            rec.write({'state': 'printed', 'printed_by_id': self.env.user.id, 'printed_at': fields.Datetime.now()})
        return self.env.ref('wd_warehouse_value_add.action_report_vas_transport_pallet_label').report_action(packages)


class StockQuantPackage(models.Model):
    _inherit = 'stock.quant.package'

    is_vas_transport_pallet = fields.Boolean(string='Is VAS Transport Pallet', readonly=True, copy=False, index=True)
    vas_transport_pallet_state = fields.Selection([('available', 'Available'), ('reserved', 'Reserved'), ('used', 'Used'), ('void', 'Void')], string='VAS Transport Pallet Status', readonly=True, copy=False, index=True)
    vas_transport_pallet_batch_id = fields.Many2one('wd.vas.transport.pallet.batch', string='Pallet Batch', readonly=True, copy=False, ondelete='restrict', index=True)
    vas_transport_pallet_reserved_by_id = fields.Many2one('res.users', string='Reserved By', readonly=True, copy=False, ondelete='restrict')
    vas_transport_pallet_reserved_at = fields.Datetime(string='Reserved At', readonly=True, copy=False)
    vas_transport_pallet_used_by_id = fields.Many2one('res.users', string='Used By', readonly=True, copy=False, ondelete='restrict')
    vas_transport_pallet_used_at = fields.Datetime(string='Used At', readonly=True, copy=False)

    def write(self, vals):
        for rec in self:
            if rec.vas_transport_pallet_batch_id and any(field_name in vals and vals[field_name] != rec[field_name] for field_name in ('name', 'barcode')):
                raise UserError(_('Generated pallet code and barcode cannot be changed.'))
        return super().write(vals)

    def action_print_selected_transport_pallet_labels(self):
        if not self:
            raise UserError(_('Select at least one available pallet code.'))
        for rec in self:
            if not rec.vas_transport_pallet_batch_id:
                raise UserError(_('Only pallet codes from a pallet batch can be printed.'))
            if rec.vas_transport_pallet_batch_id.pallet_type != 'internal' and (not rec.is_vas_transport_pallet or rec.vas_transport_pallet_state != 'available'):
                raise UserError(_('Only available transport pallet codes can be printed.'))
        return self.env.ref('wd_warehouse_value_add.action_report_vas_transport_pallet_label').report_action(self)

    def action_reserve_vas_transport_pallet(self, palletization):
        for rec in self:
            self.env.cr.execute('SELECT id FROM stock_quant_package WHERE id = %s FOR UPDATE', [rec.id])
            rec.invalidate_recordset(['is_vas_transport_pallet', 'vas_transport_pallet_state', 'vas_outbound_palletization_id'])
            if not rec.is_vas_transport_pallet or rec.vas_transport_pallet_state != 'available' or rec.vas_outbound_palletization_id:
                raise UserError(_('Transport pallet code %s is not available.') % rec.display_name)
            if palletization.state not in ('pending', 'in_progress'):
                raise UserError(_('Transport pallet code can only be reserved for an active palletization.'))
            rec.write({'vas_transport_pallet_state': 'reserved', 'vas_outbound_palletization_id': palletization.id, 'vas_transport_pallet_reserved_by_id': self.env.user.id, 'vas_transport_pallet_reserved_at': fields.Datetime.now()})
        return True

    def action_release_vas_transport_pallet(self, palletization):
        for rec in self:
            if rec.is_vas_transport_pallet and rec.vas_transport_pallet_state == 'reserved' and rec.vas_outbound_palletization_id == palletization:
                rec.write({'vas_transport_pallet_state': 'available', 'vas_outbound_palletization_id': False, 'vas_transport_pallet_reserved_by_id': False, 'vas_transport_pallet_reserved_at': False})
        return True

    def action_use_vas_transport_pallet(self, palletization):
        for rec in self:
            if rec.is_vas_transport_pallet and rec.vas_transport_pallet_state == 'reserved' and rec.vas_outbound_palletization_id == palletization:
                rec.write({'vas_transport_pallet_state': 'used', 'vas_transport_pallet_used_by_id': self.env.user.id, 'vas_transport_pallet_used_at': fields.Datetime.now()})
        return True
