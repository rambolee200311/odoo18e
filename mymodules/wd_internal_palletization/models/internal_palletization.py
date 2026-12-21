import math
from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare, float_is_zero


class InternalPalletization(models.Model):
    _name = 'wd.internal.palletization'
    _description = 'Internal Palletization'
    _order = 'id desc'

    name = fields.Char(string='Reference', required=True, readonly=True, copy=False, index=True, default='New')
    state = fields.Selection([('draft', 'Draft'), ('done', 'Done'), ('cancel', 'Cancelled')], string='Status', required=True, default='draft', copy=False, index=True)
    location_id = fields.Many2one('stock.location', string='Source Location', copy=False, index=True)
    scan_lines = fields.One2many('wd.internal.palletization.scan', 'palletization_id', string='Scans', copy=False)
    allocation_lines = fields.One2many('wd.internal.palletization.line', 'palletization_id', string='Source Allocations', copy=False)
    picking_id = fields.Many2one('stock.picking', string='Internal Transfer', readonly=True, copy=False, index=True, ondelete='restrict')
    created_by_id = fields.Many2one('res.users', string='Created By', required=True, default=lambda self: self.env.user, readonly=True, copy=False)
    confirmed_by_id = fields.Many2one('res.users', string='Confirmed By', readonly=True, copy=False)
    confirmed_at = fields.Datetime(string='Confirmed At', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        prepared_vals = []
        for values in vals_list:
            vals = dict(values)
            if not vals.get('name') or vals['name'] == 'New':
                vals['name'] = self.env['ir.sequence'].next_by_code('wd.internal.palletization') or 'New'
            prepared_vals.append(vals)
        return super().create(prepared_vals)

    def copy(self, default=None):
        for rec in self:
            raise UserError(_('Internal palletization documents cannot be copied.'))

    @api.model
    def create_session(self):
        record = self.create({})
        return record.build_response(True, _('Internal palletization %s created.') % record.name)

    def ensure_draft(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('Only draft internal palletization documents can be changed.'))
        return True

    def build_response(self, success=True, message='', current=None):
        results = []
        scan_model = self.env['wd.internal.palletization.scan']
        line_model = self.env['wd.internal.palletization.line']
        package_model = self.env['stock.quant.package']
        product_model = self.env['product.product']
        lot_model = self.env['stock.lot']
        current = dict(current or {})
        for rec in self:
            scans = scan_model.sudo().search([('palletization_id', '=', rec.id)], order='id asc')
            allocations = line_model.sudo().search([('palletization_id', '=', rec.id)], order='id asc')
            destination = package_model.sudo().search([('id', '=', current.get('destination_package_id'))], limit=1)
            product = product_model.sudo().search([('id', '=', current.get('product_id'))], limit=1)
            lot = lot_model.sudo().search([('id', '=', current.get('lot_id'))], limit=1)
            allocation_data = []
            for line in allocations:
                source_package = line.source_package_id
                destination_package = line.destination_package_id
                allocation_data.append({
                    'id': line.id,
                    'scan_id': line.scan_line_id.id,
                    'product': {'id': line.product_id.id, 'name': line.product_id.display_name, 'default_code': line.product_id.default_code},
                    'lot': {'id': line.lot_id.id, 'name': line.lot_id.name} if line.lot_id else False,
                    'source': {
                        'type': 'pallet' if source_package else 'loose', 'id': source_package.id if source_package else False,
                        'barcode': source_package.barcode if source_package else False,
                        'name': source_package.name if source_package else _('Loose stock'),
                    },
                    'destination': {
                        'id': destination_package.id, 'barcode': destination_package.barcode, 'name': destination_package.name,
                    },
                    'owner': {'id': line.owner_id.id, 'name': line.owner_id.display_name} if line.owner_id else False,
                    'quantity': line.quantity,
                    'uom': line.product_id.uom_id.name,
                    'in_date': fields.Datetime.to_string(line.source_in_date) if line.source_in_date else False,
                })
            scan_data = []
            for scan in scans:
                scan_data.append({
                    'id': scan.id,
                    'product': {'id': scan.product_id.id, 'name': scan.product_id.display_name},
                    'lot': {'id': scan.lot_id.id, 'name': scan.lot_id.name} if scan.lot_id else False,
                    'destination': {'id': scan.destination_package_id.id, 'barcode': scan.destination_package_id.barcode, 'name': scan.destination_package_id.name},
                    'quantity': scan.quantity,
                    'uom': scan.product_id.uom_id.name,
                    'sources': [item for item in allocation_data if item['scan_id'] == scan.id],
                })
            if rec.state == 'done':
                next_step = 'done'
            elif rec.state == 'cancel':
                next_step = 'cancelled'
            elif not rec.location_id:
                next_step = 'scan_location'
            elif not destination:
                next_step = 'scan_destination'
            elif not product:
                next_step = 'scan_product'
            elif product.tracking == 'serial':
                next_step = 'scan_serial'
            elif product.tracking == 'lot' and not lot:
                next_step = 'scan_lot'
            else:
                next_step = 'scan_quantity'
            current_data = {
                'destination_package_id': destination.id or False,
                'product_id': product.id or False,
                'lot_id': lot.id or False,
                'tracking_number': lot.name if lot and product and product.tracking == 'serial' else False,
                'quantity': current.get('quantity', False),
            }
            total_quantity = sum(scans.mapped('quantity'))
            allocated_quantity = sum(allocations.mapped('quantity'))
            results.append({
                'id': rec.id,
                'name': rec.name,
                'state': rec.state,
                'success': success,
                'type': 'palletization',
                'barcode': current.get('barcode', False),
                'message': message,
                'next_step': next_step,
                'current': current_data,
                'scan_state': {
                    'palletization': {'id': rec.id, 'name': rec.name, 'state': rec.state},
                    'current_location': {'id': rec.location_id.id, 'name': rec.location_id.display_name, 'barcode': rec.location_id.barcode} if rec.location_id else False,
                    'current_destination_pallet': {'id': destination.id, 'name': destination.display_name, 'barcode': destination.barcode} if destination else False,
                    'current_product': {'id': product.id, 'name': product.display_name, 'barcode': product.barcode, 'default_code': product.default_code, 'tracking': product.tracking} if product else False,
                    'current_lot': {'id': lot.id, 'name': lot.name} if lot else False,
                    'scan_lines': scan_data,
                    'source_allocations': allocation_data,
                    'summary': {'scan_count': len(scans), 'allocation_count': len(allocations), 'total_quantity': total_quantity, 'allocated_quantity': allocated_quantity, 'unallocated_quantity': total_quantity - allocated_quantity},
                    'last_scan': {'barcode': current.get('barcode', False), 'message': message},
                },
                'picking_id': rec.picking_id.id or False,
            })
        return results[0] if len(results) == 1 else results

    def get_palletization_state(self, current=None):
        results = []
        for rec in self:
            results.append(rec.build_response(True, _('Internal palletization status loaded.'), current))
        return results[0] if len(results) == 1 else results

    def scan_location(self, barcode):
        results = []
        code = (barcode or '').strip()
        for rec in self:
            try:
                rec.ensure_draft()
                if not code:
                    raise UserError(_('Please scan a location barcode.'))
                service = self.env['stock.barcode.lite.scan.service']
                location = service.get_location_from_barcode(code)
                locations = self.env['stock.location'].sudo().search([('barcode', '=', code), ('usage', '=', 'internal')], limit=2)
                if not location or not locations:
                    raise UserError(_('Internal location barcode %s was not found.') % code)
                if len(locations) > 1:
                    raise UserError(_('Internal location barcode %s is duplicated.') % code)
                location_values = {'location_id': location.id}
                if rec.location_id and rec.location_id != location:
                    existing_scans = self.env['wd.internal.palletization.scan'].sudo().search([('palletization_id', '=', rec.id)], limit=1)
                    if existing_scans:
                        raise UserError(_('Reset this document before changing its scanned location.'))
                rec.write(location_values)
                results.append(rec.build_response(True, _('Location %s selected.') % location.display_name, {'barcode': code}))
            except UserError as error:
                results.append(rec.build_response(False, str(error), {'barcode': code}))
        return results[0] if len(results) == 1 else results

    def scan_destination(self, barcode, destination_package_id=False):
        results = []
        code = (barcode or '').strip()
        for rec in self:
            current = {'destination_package_id': destination_package_id or False, 'barcode': code}
            try:
                rec.ensure_draft()
                if not rec.location_id:
                    raise UserError(_('Scan the source location first.'))
                if not code:
                    raise UserError(_('Please scan a destination pallet barcode.'))
                service = self.env['stock.barcode.lite.scan.service']
                package = service.get_package_from_barcode(code)
                packages = self.env['stock.quant.package'].sudo().search([('barcode', '=', code)], limit=2)
                if not package or not packages:
                    raise UserError(_('Destination pallet barcode %s was not found.') % code)
                if len(packages) > 1:
                    raise UserError(_('Destination pallet barcode %s is duplicated.') % code)
                rec.check_destination_package(package)
                current = {'destination_package_id': package.id, 'barcode': code}
                results.append(rec.build_response(True, _('Destination pallet %s selected.') % (package.name or package.barcode), current))
            except UserError as error:
                results.append(rec.build_response(False, str(error), current))
        return results[0] if len(results) == 1 else results

    def check_destination_package(self, package):
        for rec in self:
            rec.ensure_draft()
            if not rec.location_id:
                raise UserError(_('Scan the source location first.'))
            if package.lifecycle_state:
                raise UserError(_('Used or closed pallets cannot be reused as destinations.'))
            if package.is_vas_transport_pallet or (package.vas_transport_pallet_batch_id and package.vas_transport_pallet_batch_id.pallet_type != 'internal'):
                raise UserError(_('Transport pallets cannot be used as internal palletization destinations.'))
            occupied_quant = self.env['stock.quant'].sudo().search([('package_id', '=', package.id)], limit=1)
            if occupied_quant:
                raise UserError(_('Destination pallet %s has already held stock or is not empty.') % (package.name or package.barcode))
            other_scans = self.env['wd.internal.palletization.scan'].sudo().search([
                ('palletization_id', '!=', rec.id), ('palletization_id.state', '=', 'draft'), ('destination_package_id', '=', package.id),
            ], limit=1)
            if other_scans:
                raise UserError(_('Destination pallet %s is already selected in another active document.') % (package.name or package.barcode))
        return True

    def scan_product(self, barcode, destination_package_id=False):
        results = []
        code = (barcode or '').strip()
        for rec in self:
            current = {'destination_package_id': destination_package_id or False, 'barcode': code}
            try:
                rec.ensure_draft()
                if not rec.location_id:
                    raise UserError(_('Scan the source location first.'))
                package = self.env['stock.quant.package'].sudo().search([('id', '=', destination_package_id)], limit=1)
                if not package:
                    raise UserError(_('Scan a destination pallet first.'))
                rec.check_destination_package(package)
                if not code:
                    raise UserError(_('Please scan a product barcode.'))
                products = self.env['stock.barcode.lite.scan.service'].get_incoming_product_from_barcode(code)
                if not products:
                    raise UserError(_('Product %s was not found.') % code)
                if len(products) > 1:
                    raise UserError(_('Product barcode or name %s is duplicated.') % code)
                product = products[0]
                if not product.is_storable:
                    raise UserError(_('Product %s is not stock-managed.') % product.display_name)
                current = {'destination_package_id': package.id, 'product_id': product.id, 'barcode': code}
                results.append(rec.build_response(True, _('Product %s selected.') % product.display_name, current))
            except UserError as error:
                results.append(rec.build_response(False, str(error), current))
        return results[0] if len(results) == 1 else results

    def scan_lot(self, barcode, product_id=False, destination_package_id=False):
        results = []
        code = (barcode or '').strip()
        for rec in self:
            current = {'destination_package_id': destination_package_id or False, 'product_id': product_id or False, 'barcode': code}
            try:
                rec.ensure_draft()
                if not rec.location_id:
                    raise UserError(_('Scan the source location first.'))
                product = self.env['product.product'].sudo().search([('id', '=', product_id)], limit=1)
                if not product or product.tracking != 'lot':
                    raise UserError(_('Scan a lot-tracked product first.'))
                destination = self.env['stock.quant.package'].sudo().search([('id', '=', destination_package_id)], limit=1)
                if not destination:
                    raise UserError(_('Scan a destination pallet first.'))
                rec.check_destination_package(destination)
                if not code:
                    raise UserError(_('Please scan a lot number.'))
                lots = self.env['stock.lot'].sudo().search([('name', '=', code), ('product_id', '=', product.id)], order='id asc')
                if not lots:
                    same_code_lots = self.env['stock.lot'].sudo().search([('name', '=', code)], limit=1)
                    if same_code_lots:
                        raise UserError(_('Lot %s belongs to a different product.') % code)
                    raise UserError(_('Lot %s was not found.') % code)
                quants = self.env['stock.quant'].sudo().search([
                    ('location_id', '=', rec.location_id.id), ('product_id', '=', product.id), ('lot_id', 'in', lots.ids), ('quantity', '>', 0),
                ], order='in_date asc, id asc')
                staged_lines = self.env['wd.internal.palletization.line'].sudo().search([
                    ('palletization_id', '=', rec.id), ('source_quant_id', 'in', quants.ids),
                ])
                staged_by_quant = {}
                for line in staged_lines:
                    staged_by_quant[line.source_quant_id.id] = staged_by_quant.get(line.source_quant_id.id, 0.0) + line.quantity
                available_lots = set()
                for quant in quants:
                    available = quant.quantity - quant.reserved_quantity - staged_by_quant.get(quant.id, 0.0)
                    if float_compare(available, 0.0, precision_rounding=product.uom_id.rounding) > 0:
                        available_lots.add(quant.lot_id.id)
                if not available_lots:
                    raise UserError(_('Lot %s has no available stock in the scanned location.') % code)
                if len(available_lots) > 1:
                    raise UserError(_('Lot number %s is ambiguous in the scanned location.') % code)
                current.update({'lot_id': next(lot_id for lot_id in lots.ids if lot_id in available_lots)})
                results.append(rec.build_response(True, _('Lot %s selected.') % code, current))
            except UserError as error:
                results.append(rec.build_response(False, str(error), current))
        return results[0] if len(results) == 1 else results

    def scan_serial(self, barcode, product_id=False, destination_package_id=False):
        results = []
        code = (barcode or '').strip()
        for rec in self:
            current = {'destination_package_id': destination_package_id or False, 'product_id': product_id or False, 'barcode': code}
            try:
                rec.ensure_draft()
                if not rec.location_id:
                    raise UserError(_('Scan the source location first.'))
                product = self.env['product.product'].sudo().search([('id', '=', product_id)], limit=1)
                if not product or product.tracking != 'serial':
                    raise UserError(_('Scan a serial-tracked product first.'))
                destination = self.env['stock.quant.package'].sudo().search([('id', '=', destination_package_id)], limit=1)
                if not destination:
                    raise UserError(_('Scan a destination pallet first.'))
                rec.check_destination_package(destination)
                if not code:
                    raise UserError(_('Please scan a serial number.'))
                lots = self.env['stock.lot'].sudo().search([('name', '=', code), ('product_id', '=', product.id)], order='id asc')
                if not lots:
                    same_code_lots = self.env['stock.lot'].sudo().search([('name', '=', code)], limit=1)
                    if same_code_lots:
                        raise UserError(_('Serial number %s belongs to a different product.') % code)
                    raise UserError(_('Serial number %s was not found.') % code)
                duplicate_scan = self.env['wd.internal.palletization.scan'].sudo().search([
                    ('palletization_id', '=', rec.id), ('lot_id', 'in', lots.ids),
                ], limit=1)
                if duplicate_scan:
                    raise UserError(_('Serial number %s has already been scanned in this document.') % code)
                quants = self.env['stock.quant'].sudo().search([
                    ('location_id', '=', rec.location_id.id), ('product_id', '=', product.id), ('lot_id', 'in', lots.ids), ('quantity', '>', 0),
                ], order='in_date asc, id asc')
                staged_lines = self.env['wd.internal.palletization.line'].sudo().search([
                    ('palletization_id', '=', rec.id), ('source_quant_id', 'in', quants.ids),
                ])
                staged_by_quant = {}
                for line in staged_lines:
                    staged_by_quant[line.source_quant_id.id] = staged_by_quant.get(line.source_quant_id.id, 0.0) + line.quantity
                available_quants = quants.filtered(lambda quant: float_compare(
                    quant.quantity - quant.reserved_quantity - staged_by_quant.get(quant.id, 0.0), 1.0,
                    precision_rounding=product.uom_id.rounding,
                ) >= 0)
                if len(available_quants) != 1 or float_compare(sum(available_quants.mapped('quantity')), 1.0, precision_rounding=product.uom_id.rounding) != 0:
                    raise UserError(_('Serial number %s is unavailable or duplicated in the scanned location.') % code)
                lot = available_quants.lot_id
                result = rec.allocate_scanned_quantity(product, lot, 1.0, current)
                result['message'] = _('Serial number %s allocated.') % code
                results.append(result)
            except UserError as error:
                results.append(rec.build_response(False, str(error), current))
        return results[0] if len(results) == 1 else results

    def submit_quantity(self, quantity, product_id=False, lot_id=False, destination_package_id=False):
        results = []
        for rec in self:
            current = {'destination_package_id': destination_package_id or False, 'product_id': product_id or False, 'lot_id': lot_id or False, 'quantity': quantity, 'barcode': str(quantity)}
            try:
                rec.ensure_draft()
                if not rec.location_id:
                    raise UserError(_('Scan the source location first.'))
                product = self.env['product.product'].sudo().search([('id', '=', product_id)], limit=1)
                if not product:
                    raise UserError(_('Scan a product first.'))
                destination = self.env['stock.quant.package'].sudo().search([('id', '=', destination_package_id)], limit=1)
                if not destination:
                    raise UserError(_('Scan a destination pallet first.'))
                rec.check_destination_package(destination)
                if product.tracking == 'serial':
                    raise UserError(_('Scan one serial number at a time for this product.'))
                lot = self.env['stock.lot'].sudo().search([('id', '=', lot_id), ('product_id', '=', product.id)], limit=1) if lot_id else self.env['stock.lot']
                if product.tracking == 'lot' and not lot:
                    raise UserError(_('Scan a lot before entering its quantity.'))
                try:
                    amount = float(quantity)
                except (TypeError, ValueError):
                    raise UserError(_('Enter a valid quantity.'))
                if not math.isfinite(amount) or float_compare(amount, 0.0, precision_rounding=product.uom_id.rounding) <= 0:
                    raise UserError(_('Quantity must be greater than zero.'))
                result = rec.allocate_scanned_quantity(product, lot, amount, current)
                result['message'] = _('Quantity allocated: %s %s.') % (amount, product.uom_id.name)
                results.append(result)
            except UserError as error:
                results.append(rec.build_response(False, str(error), current))
        return results[0] if len(results) == 1 else results

    def allocate_scanned_quantity(self, product, lot, quantity, current):
        results = []
        current = dict(current or {})
        for rec in self:
            rec.ensure_draft()
            destination = self.env['stock.quant.package'].sudo().search([('id', '=', current.get('destination_package_id'))], limit=1)
            if not rec.location_id or not destination:
                raise UserError(_('Scan the source location and destination pallet first.'))
            rec.check_destination_package(destination)
            if product.tracking == 'lot' and not lot:
                raise UserError(_('A lot is required for this product.'))
            if product.tracking == 'serial' and (not lot or float_compare(quantity, 1.0, precision_rounding=product.uom_id.rounding) != 0):
                raise UserError(_('A serial-tracked product must be allocated one unit per serial number.'))
            if lot and lot.product_id != product:
                raise UserError(_('The scanned lot does not belong to the selected product.'))
            domain = [('location_id', '=', rec.location_id.id), ('product_id', '=', product.id), ('quantity', '>', 0)]
            if lot:
                domain.append(('lot_id', '=', lot.id))
            else:
                domain.append(('lot_id', '=', False))
            quants = self.env['stock.quant'].sudo().search(domain, order='in_date asc, id asc')
            if not quants:
                raise UserError(_('No source stock is available for product %s in the scanned location.') % product.display_name)
            staged_lines = self.env['wd.internal.palletization.line'].sudo().search([
                ('palletization_id', '=', rec.id), ('source_quant_id', 'in', quants.ids),
            ])
            staged_by_quant = {}
            for line in staged_lines:
                staged_by_quant[line.source_quant_id.id] = staged_by_quant.get(line.source_quant_id.id, 0.0) + line.quantity
            remaining = quantity
            allocation_values = []
            rounding = product.uom_id.rounding
            for quant in quants:
                available = quant.quantity - quant.reserved_quantity - staged_by_quant.get(quant.id, 0.0)
                if float_compare(available, 0.0, precision_rounding=rounding) <= 0:
                    continue
                allocated = min(remaining, available)
                if float_compare(allocated, 0.0, precision_rounding=rounding) > 0:
                    allocation_values.append({
                        'palletization_id': rec.id,
                        'source_quant_id': quant.id,
                        'source_package_id': quant.package_id.id or False,
                        'destination_package_id': destination.id,
                        'product_id': product.id,
                        'lot_id': lot.id if lot else False,
                        'owner_id': quant.owner_id.id or False,
                        'source_company_id': quant.company_id.id or False,
                        'source_in_date': quant.in_date or False,
                        'source_quantity': quant.quantity,
                        'source_reserved_quantity': quant.reserved_quantity,
                        'quantity': allocated,
                    })
                    remaining -= allocated
                if float_is_zero(remaining, precision_rounding=rounding):
                    remaining = 0.0
                    break
            if not float_is_zero(remaining, precision_rounding=rounding):
                raise UserError(_('Requested quantity exceeds available stock in the scanned location.'))
            scan_line = self.env['wd.internal.palletization.scan'].create({
                'palletization_id': rec.id,
                'destination_package_id': destination.id,
                'product_id': product.id,
                'lot_id': lot.id if lot else False,
                'quantity': quantity,
            })
            for vals in allocation_values:
                vals['scan_line_id'] = scan_line.id
            self.env['wd.internal.palletization.line'].create(allocation_values)
            current['destination_package_id'] = destination.id
            results.append(rec.build_response(True, _('Source allocations prepared.'), current))
        return results[0] if len(results) == 1 else results

    def verify_palletization_allocations(self):
        self.ensure_draft()
        results = []
        for rec in self:
            scan_lines = self.env['wd.internal.palletization.scan'].sudo().search([('palletization_id', '=', rec.id)], order='id asc')
            allocation_lines = self.env['wd.internal.palletization.line'].sudo().search([('palletization_id', '=', rec.id)], order='id asc')
            if not scan_lines or not allocation_lines:
                raise UserError(_('Scan at least one product and quantity before confirming.'))
            source_quant_ids = allocation_lines.mapped('source_quant_id').ids
            source_quants = self.env['stock.quant'].sudo().search([('id', 'in', source_quant_ids)])
            source_quants.invalidate_recordset(['quantity', 'reserved_quantity', 'in_date', 'location_id', 'product_id', 'lot_id', 'package_id', 'owner_id', 'company_id'])
            quant_by_id = {quant.id: quant for quant in source_quants}
            for line in allocation_lines:
                quant = quant_by_id.get(line.source_quant_id.id)
                if not quant:
                    raise UserError(_('A source stock quant was removed after scanning. Reallocate the document.'))
                rounding = line.product_id.uom_id.rounding
                if (
                    quant.location_id.id != rec.location_id.id or quant.product_id != line.product_id or quant.lot_id != line.lot_id
                    or quant.package_id != line.source_package_id or quant.owner_id != line.owner_id or quant.company_id != line.source_company_id
                ):
                    raise UserError(_('A source stock identity changed after scanning. Reallocate the document.'))
                if (
                    float_compare(quant.quantity, line.source_quantity, precision_rounding=rounding)
                    or float_compare(quant.reserved_quantity, line.source_reserved_quantity, precision_rounding=rounding)
                    or quant.in_date != line.source_in_date
                ):
                    raise UserError(_('Source stock changed after scanning. Reallocate the document.'))
            used_by_quant = {}
            for scan in scan_lines:
                scan_allocations = allocation_lines.filtered(lambda line: line.scan_line_id == scan)
                if not scan_allocations or any(
                    line.product_id != scan.product_id or line.lot_id != scan.lot_id
                    or line.destination_package_id != scan.destination_package_id
                    for line in scan_allocations
                ):
                    raise UserError(_('A scanned product or destination does not match its source allocations.'))
                rounding = scan.product_id.uom_id.rounding
                if float_compare(sum(scan_allocations.mapped('quantity')), scan.quantity, precision_rounding=rounding):
                    raise UserError(_('Scanned quantity does not match its source allocations.'))
                domain = [('location_id', '=', rec.location_id.id), ('product_id', '=', scan.product_id.id), ('quantity', '>', 0)]
                if scan.lot_id:
                    domain.append(('lot_id', '=', scan.lot_id.id))
                else:
                    domain.append(('lot_id', '=', False))
                quants = self.env['stock.quant'].sudo().search(domain, order='in_date asc, id asc')
                remaining = scan.quantity
                expected = {}
                for quant in quants:
                    available = quant.quantity - quant.reserved_quantity - used_by_quant.get(quant.id, 0.0)
                    if float_compare(available, 0.0, precision_rounding=rounding) <= 0:
                        continue
                    allocated = min(remaining, available)
                    if float_compare(allocated, 0.0, precision_rounding=rounding) > 0:
                        expected[quant.id] = allocated
                        used_by_quant[quant.id] = used_by_quant.get(quant.id, 0.0) + allocated
                        remaining -= allocated
                    if float_is_zero(remaining, precision_rounding=rounding):
                        remaining = 0.0
                        break
                if not float_is_zero(remaining, precision_rounding=rounding):
                    raise UserError(_('Available stock changed after scanning. Reallocate the document.'))
                actual = {}
                for line in scan_allocations:
                    if not line.source_quant_id:
                        raise UserError(_('A source stock quant was removed after scanning. Reallocate the document.'))
                    actual[line.source_quant_id.id] = actual.get(line.source_quant_id.id, 0.0) + line.quantity
                if set(expected) != set(actual) or any(float_compare(expected[quant_id], actual.get(quant_id, 0.0), precision_rounding=rounding) for quant_id in expected):
                    raise UserError(_('FIFO source allocations changed after scanning. Reallocate the document.'))
            companies = allocation_lines.mapped('source_company_id').filtered(lambda company: company)
            if len(companies) > 1:
                raise UserError(_('Selected source stock belongs to multiple companies. Split the palletization by company.'))
            company = companies[:1]
            if not company:
                company = rec.location_id.company_id or rec.location_id.warehouse_id.company_id
            if not company:
                raise UserError(_('Cannot determine a company for the internal transfer. Set a company on the location or its warehouse.'))
            if rec.location_id.company_id and rec.location_id.company_id != company:
                raise UserError(_('Source stock company does not match the scanned location company.'))
            if company.id not in self.env.user.company_ids.ids:
                raise UserError(_('Your user is not allowed to operate in the source stock company.'))
            results.append({'scan_lines': scan_lines, 'allocation_lines': allocation_lines, 'company': company})
        return results[0] if len(results) == 1 else results

    def action_confirm_palletization(self):
        results = []
        for rec in self:
            try:
                rec.ensure_draft()
                verified = rec.verify_palletization_allocations()
                scan_lines = verified['scan_lines']
                allocation_lines = verified['allocation_lines']
                company = verified['company']
                destination_packages = scan_lines.mapped('destination_package_id')
                other_scans = self.env['wd.internal.palletization.scan'].sudo().search([
                    ('palletization_id', '!=', rec.id), ('palletization_id.state', '=', 'draft'), ('destination_package_id', 'in', destination_packages.ids),
                ], limit=1)
                if other_scans:
                    raise UserError(_('A destination pallet is selected in another active document.'))
                for package in destination_packages:
                    rec.check_destination_package(package)
                location = rec.location_id
                picking_type = location.warehouse_id.int_type_id
                if not picking_type or picking_type.code != 'internal' or picking_type.company_id != company:
                    picking_types = self.env['stock.picking.type'].sudo().search(
                        [('code', '=', 'internal'), ('company_id', '=', company.id)], order='sequence asc, id asc', limit=1,
                    )
                    if not picking_types:
                        raise UserError(_('No internal transfer operation type is configured for the source company.'))
                    picking_type = picking_types
                picking = self.env['stock.picking']
                with self.env.cr.savepoint():
                    picking = self.env['stock.picking'].with_company(company).create({
                        'picking_type_id': picking_type.id,
                        'company_id': company.id,
                        'location_id': location.id,
                        'location_dest_id': location.id,
                        'origin': rec.name,
                        'internal_palletization_id': rec.id,
                    })
                    for line in allocation_lines:
                        move = self.env['stock.move'].with_company(company).create({
                            'name': line.product_id.display_name,
                            'product_id': line.product_id.id,
                            'product_uom': line.product_id.uom_id.id,
                            'product_uom_qty': line.quantity,
                            'location_id': location.id,
                            'location_dest_id': location.id,
                            'picking_id': picking.id,
                            'picking_type_id': picking_type.id,
                            'company_id': company.id,
                        })
                        quant_model = move.env['stock.quant'].sudo()
                        source_quant = quant_model.browse(line.source_quant_id.id)
                        quant_cache = defaultdict(lambda: quant_model)
                        source_key = (line.product_id.id, location.id, line.lot_id.id or False, line.source_package_id.id or False, line.owner_id.id or False)
                        quant_cache[source_key] = source_quant
                        if line.lot_id:
                            untracked_key = (line.product_id.id, location.id, False, line.source_package_id.id or False, line.owner_id.id or False)
                            quant_cache[untracked_key] = quant_model
                        taken = move.with_context(quants_cache=quant_cache)._update_reserved_quantity(
                            line.quantity, location, lot_id=line.lot_id, package_id=line.source_package_id, owner_id=line.owner_id, strict=True,
                        )
                        rounding = line.product_id.uom_id.rounding
                        if float_compare(taken, line.quantity, precision_rounding=rounding):
                            raise UserError(_('Source stock changed during confirmation. Reallocate the document.'))
                        move_lines = move.move_line_ids
                        if not move_lines or float_compare(sum(move_lines.mapped('quantity')), line.quantity, precision_rounding=rounding):
                            raise UserError(_('Odoo could not reserve the exact scanned source allocation.'))
                        if any(
                            move_line.location_id != location or move_line.product_id != line.product_id
                            or move_line.lot_id != line.lot_id or move_line.package_id != line.source_package_id
                            or move_line.owner_id != line.owner_id for move_line in move_lines
                        ):
                            raise UserError(_('Odoo selected a different source stock identity. Reallocate the document.'))
                        move_lines.write({'result_package_id': line.destination_package_id.id, 'picked': True})
                    validation_result = picking.with_company(company).with_context(skip_backorder=True).button_validate()
                    if validation_result is not True or picking.state != 'done':
                        raise UserError(_('The internal transfer did not complete. Please review the picking and retry.'))
                    completed_at = picking.date_done or fields.Datetime.now()
                    package_model = self.env['stock.quant.package']
                    for destination_id in destination_packages.ids:
                        destination = package_model.browse(destination_id)
                        if destination.lifecycle_state == 'closed':
                            raise UserError(_('A destination pallet was closed during confirmation.'))
                        destination.write({'lifecycle_state': 'active', 'lifecycle_start_datetime': completed_at, 'consumed_datetime': False, 'internal_palletization_id': rec.id})
                    source_package_ids = allocation_lines.mapped('source_package_id').ids
                    quant_model = self.env['stock.quant']
                    for source_package_id in source_package_ids:
                        source_package = package_model.browse(source_package_id)
                        if source_package.lifecycle_state == 'closed':
                            continue
                        remaining_quants = quant_model.sudo().search([
                            ('package_id', '=', source_package_id), ('location_id.usage', '=', 'internal'), ('quantity', '>', 0),
                        ], limit=1)
                        if remaining_quants:
                            values = {}
                            if source_package.lifecycle_state != 'active':
                                values.update({'lifecycle_state': 'active', 'lifecycle_start_datetime': completed_at, 'consumed_datetime': False})
                            elif not source_package.lifecycle_start_datetime:
                                values['lifecycle_start_datetime'] = completed_at
                            if values:
                                source_package.write(values)
                        else:
                            source_package.write({'lifecycle_state': 'consumed', 'consumed_datetime': completed_at})
                    rec.write({
                        'picking_id': picking.id, 'state': 'done', 'confirmed_by_id': self.env.user.id, 'confirmed_at': completed_at,
                    })
                results.append(rec.build_response(True, _('Palletization confirmed with internal transfer %s.') % picking.name))
            except UserError as error:
                results.append(rec.build_response(False, str(error)))
        return results[0] if len(results) == 1 else results

    def action_confirm_palletization_from_form(self):
        for rec in self:
            result = rec.action_confirm_palletization()
            if not result.get('success'):
                raise UserError(result.get('message') or _('Internal palletization could not be confirmed.'))
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': _('Internal Palletization'), 'message': _('Palletization confirmed.'), 'type': 'success', 'sticky': False, 'next': {'type': 'ir.actions.client', 'tag': 'reload'}}}

    def action_reset_palletization(self):
        results = []
        scan_model = self.env['wd.internal.palletization.scan']
        line_model = self.env['wd.internal.palletization.line']
        for rec in self:
            try:
                rec.ensure_draft()
                line_ids = line_model.sudo().search([('palletization_id', '=', rec.id)]).ids
                scan_ids = scan_model.sudo().search([('palletization_id', '=', rec.id)]).ids
                line_model.browse(line_ids).unlink()
                scan_model.browse(scan_ids).unlink()
                rec.write({'location_id': False})
                results.append(rec.build_response(True, _('Internal palletization scans reset.')))
            except UserError as error:
                results.append(rec.build_response(False, str(error)))
        return results[0] if len(results) == 1 else results

    def action_cancel_palletization(self):
        results = []
        for rec in self:
            try:
                rec.ensure_draft()
                rec.write({'state': 'cancel'})
                results.append(rec.build_response(True, _('Internal palletization cancelled.')))
            except UserError as error:
                results.append(rec.build_response(False, str(error)))
        return results[0] if len(results) == 1 else results


class InternalPalletizationScan(models.Model):
    _name = 'wd.internal.palletization.scan'
    _description = 'Internal Palletization Scan'
    _order = 'id desc'

    palletization_id = fields.Many2one('wd.internal.palletization', string='Internal Palletization', required=True, index=True, ondelete='cascade')
    destination_package_id = fields.Many2one('stock.quant.package', string='Destination Pallet', required=True, index=True, ondelete='restrict')
    product_id = fields.Many2one('product.product', string='Product', required=True, index=True, ondelete='restrict')
    lot_id = fields.Many2one('stock.lot', string='Lot / Serial', index=True, ondelete='restrict')
    quantity = fields.Float(string='Scanned Quantity', required=True, digits='Product Unit of Measure')

class InternalPalletizationLine(models.Model):
    _name = 'wd.internal.palletization.line'
    _description = 'Internal Palletization Source Allocation'
    _order = 'id desc'

    palletization_id = fields.Many2one('wd.internal.palletization', string='Internal Palletization', required=True, index=True, ondelete='cascade')
    scan_line_id = fields.Many2one('wd.internal.palletization.scan', string='Scan', required=True, index=True, ondelete='cascade')
    source_quant_id = fields.Many2one('stock.quant', string='Source Quant', index=True, ondelete='set null')
    source_package_id = fields.Many2one('stock.quant.package', string='Source Pallet', index=True, ondelete='restrict')
    destination_package_id = fields.Many2one('stock.quant.package', string='Destination Pallet', required=True, index=True, ondelete='restrict')
    product_id = fields.Many2one('product.product', string='Product', required=True, index=True, ondelete='restrict')
    lot_id = fields.Many2one('stock.lot', string='Lot / Serial', index=True, ondelete='restrict')
    owner_id = fields.Many2one('res.partner', string='Owner', index=True, ondelete='restrict')
    source_company_id = fields.Many2one('res.company', string='Source Company', index=True, ondelete='restrict')
    source_in_date = fields.Datetime(string='Source FIFO Date')
    source_quantity = fields.Float(string='Source Quantity Snapshot', digits='Product Unit of Measure')
    source_reserved_quantity = fields.Float(string='Source Reserved Snapshot', digits='Product Unit of Measure')
    quantity = fields.Float(string='Allocated Quantity', required=True, digits='Product Unit of Measure')

    @api.onchange('scan_line_id')
    def onchange_scan_line(self):
        for rec in self:
            scan = rec.scan_line_id.sudo()
            if scan:
                rec.palletization_id = scan.palletization_id.id
                rec.destination_package_id = scan.destination_package_id.id
                rec.product_id = scan.product_id.id
                rec.lot_id = scan.lot_id.id
            else:
                rec.destination_package_id = False
                rec.product_id = False
                rec.lot_id = False

    @api.onchange('source_quant_id')
    def onchange_source_quant(self):
        for rec in self:
            quant = rec.source_quant_id.sudo()
            if quant:
                rec.source_package_id = quant.package_id.id
                rec.product_id = quant.product_id.id
                rec.lot_id = quant.lot_id.id
                rec.owner_id = quant.owner_id.id
                rec.source_company_id = quant.company_id.id
                rec.source_in_date = quant.in_date
                rec.source_quantity = quant.quantity
                rec.source_reserved_quantity = quant.reserved_quantity
            else:
                rec.source_package_id = False
                rec.owner_id = False
                rec.source_company_id = False
                rec.source_in_date = False
                rec.source_quantity = 0.0
                rec.source_reserved_quantity = 0.0

