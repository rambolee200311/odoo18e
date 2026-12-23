# -*- coding: utf-8 -*-

from odoo import _, api, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare


class WarehouseValueAddScanService(models.AbstractModel):
    _inherit = 'stock.barcode.lite.scan.service'

    @api.model
    def process_outbound_confirmation_scan(self, code, confirmation_id=False):
        code = (code or '').strip()
        if not confirmation_id and code:
            pickings = self.get_outbound_confirmation_pickings_from_barcode(code)
            palletization_model = self.env['wd.vas.outbound.palletization']
            palletization_ids = []
            if pickings:
                palletization_ids = palletization_model.sudo().search(
                    [('picking_ids', 'in', pickings.ids), ('state', '=', 'in_progress')], limit=2
                ).ids
            if len(palletization_ids) == 1:
                palletization = palletization_model.browse(palletization_ids)
                palletization.check_access_rights('read')
                palletization.check_access_rule('read')
                vas_order = palletization.vas_order_id
                vas_order.check_access_rights('read')
                vas_order.check_access_rule('read')
                vas_order.check_action_access()
                return {
                    'success': True,
                    'type': 'resume_palletization',
                    'message': _('Continue this outbound palletization before secondary outbound confirmation.'),
                    'next_step': 'resume_palletization',
                    'vas_order_id': vas_order.id,
                    'palletization_id': palletization.id,
                    'palletization_name': palletization.name,
                }
        return super().process_outbound_confirmation_scan(code, confirmation_id)

    @api.model
    def get_vas_outbound_palletization(self, palletization_id):
        palletization_model = self.env['wd.vas.outbound.palletization']
        palletization_ids = palletization_model.sudo().search([('id', '=', palletization_id)], limit=1).ids
        palletization = palletization_model.browse(palletization_ids)
        if not palletization:
            raise UserError(_('Outbound palletization was not found.'))
        palletization.check_access_rights('read')
        palletization.check_access_rule('read')
        return palletization

    @api.model
    def get_vas_outbound_palletization_move_lines(self, palletization, source_package_id=None, product_id=False, lot_id=False):
        move_line_model = self.env['stock.move.line']
        domain = [('picking_id', 'in', palletization.picking_ids.ids), ('state', '!=', 'cancel'), ('quantity', '>', 0)]
        if source_package_id is not None:
            domain.append(('package_id', '=', source_package_id or False))
        if product_id:
            domain.append(('product_id', '=', product_id))
        if lot_id:
            domain.append(('lot_id', '=', lot_id))
        move_line_ids = move_line_model.sudo().search(domain, order='id').ids
        return move_line_model.browse(move_line_ids)

    @api.model
    def get_vas_outbound_palletization_remaining_quantity(self, palletization, move_line):
        allocated_quantity = sum(palletization.palletization_lines.filtered(lambda line: line.source_move_line_id == move_line).mapped('quantity'))
        return max(move_line.quantity - allocated_quantity, 0.0)

    @api.model
    def get_vas_outbound_palletization_available_move_lines(self, palletization, source_package_id=None, product_id=False, lot_id=False):
        return self.get_vas_outbound_palletization_move_lines(palletization, source_package_id, product_id, lot_id).filtered(lambda line: self.get_vas_outbound_palletization_remaining_quantity(palletization, line) > 0)

    @api.model
    def build_vas_outbound_palletization_result(self, success, message, next_step='scan_destination_or_direct_outbound', context=None):
        current = dict(context or {})
        current.setdefault('barcode', self.env.context.get('vas_outbound_palletization_barcode', False))
        palletization = self.env['wd.vas.outbound.palletization'].browse(self.env.context.get('vas_outbound_palletization_id'))
        return {'success': success, 'type': 'palletization', 'barcode': current.get('barcode', False), 'message': message, 'next_step': next_step, 'current': {'destination_package_id': current.get('destination_package_id', False), 'source_package_id': current.get('source_package_id', False), 'product_id': current.get('product_id', False), 'lot_id': current.get('lot_id', False), 'tracking_number': current.get('tracking_number', current.get('lot_name', False)), 'quantity': current.get('quantity', False)}, 'scan_state': self.get_vas_outbound_palletization_scan_data(palletization, current, message)}

    @api.model
    def get_vas_outbound_palletization_scan_state(self, palletization_id):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id)
        if palletization.state in ('pending', 'in_progress'):
            palletization.lock_for_update()
            move_lines = palletization.get_picking_move_lines()
            for source_package in move_lines.mapped('package_id').sorted('id'):
                source_lines = move_lines.filtered(lambda line: line.package_id == source_package)
                if not any(line.outbound_charge_billing_object == 'pallet' for line in source_lines):
                    continue
                can_clear, _message = self.can_vas_outbound_palletization_direct(palletization, source_package)
                if can_clear:
                    self.env['wd.vas.outbound.palletization.line'].create([{'palletization_id': palletization.id, 'source_move_line_id': line.id, 'quantity': line.quantity, 'destination_package_id': source_package.id, 'handling_type': 'direct_outbound'} for line in source_lines])
            next_step, context = self.get_vas_outbound_palletization_next_step_after_allocation(palletization, False)
        else:
            next_step, context = ('validated', {}) if palletization.state == 'validated' else ('scan_destination_or_direct_outbound', {})
        has_preloaded_whole_pallets = any(line.handling_type == 'direct_outbound' and line.source_package_id and line.source_move_line_id.outbound_charge_billing_object == 'pallet' for line in palletization.palletization_lines)
        message = _('Palletization is validated.') if palletization.state == 'validated' else _('Eligible whole pallets are listed as outbound pallets. Scan one only if you need to add loose goods to it.') if has_preloaded_whole_pallets else _('Scan an initial pallet. New pallets can be used as destinations; existing pallets are checked against this outbound.')
        return self.build_vas_outbound_palletization_result(True, message, next_step, context)

    @api.model
    def get_vas_outbound_palletization_scan_data(self, palletization, current, message):
        package_model = self.env['stock.quant.package']
        product_model = self.env['product.product']
        lot_model = self.env['stock.lot']
        source_package = package_model.browse(current.get('source_package_id'))
        destination_package = package_model.browse(current.get('destination_package_id'))
        product = product_model.browse(current.get('product_id'))
        lot = lot_model.browse(current.get('lot_id'))
        transport_pallets = {}
        reused_destination_ids = []
        whole_and_loose_destination_ids = []
        palletized_destinations = palletization.palletization_lines.filtered(lambda line: line.handling_type == 'palletize').mapped('destination_package_id') - palletization.transport_pallet_ids
        for destination_package in palletized_destinations:
            source_rows = palletization.palletization_lines.filtered(lambda line: line.source_package_id == destination_package)
            destination_rows = palletization.palletization_lines.filtered(lambda line: line.handling_type == 'palletize' and line.destination_package_id == destination_package)
            if source_rows and all(line.handling_type == 'palletize' and line.destination_package_id != destination_package for line in source_rows):
                reused_destination_ids.append(destination_package.id)
            elif source_rows and all(line.handling_type == 'direct_outbound' and line.destination_package_id == destination_package and line.source_move_line_id.outbound_charge_billing_object == 'pallet' for line in source_rows) and any(line.source_move_line_id.outbound_charge_billing_object == 'carton' for line in destination_rows):
                whole_and_loose_destination_ids.append(destination_package.id)
            else:
                reused_destination_ids.append(destination_package.id)
        assigned_quantity = 0.0
        for package in palletization.transport_pallet_ids.sorted('id'):
            transport_pallets[package.id] = {'id': package.id, 'name': package.display_name, 'barcode': package.barcode, 'is_transport_pallet': True, 'is_reused_existing_pallet': False, 'is_whole_and_loose_pallet': False, 'source_pallets': {}}
        for allocation in palletization.palletization_lines.sorted('id'):
            destination = allocation.destination_package_id
            pallet_data = transport_pallets.setdefault(destination.id, {'id': destination.id, 'name': destination.display_name, 'barcode': destination.barcode, 'is_transport_pallet': destination in palletization.transport_pallet_ids, 'is_reused_existing_pallet': destination.id in reused_destination_ids, 'is_whole_and_loose_pallet': destination.id in whole_and_loose_destination_ids, 'source_pallets': {}})
            source_pallet_data = pallet_data['source_pallets'].setdefault(allocation.source_package_id.id or 0, {'id': allocation.source_package_id.id or False, 'source_package_id': allocation.source_package_id.id or False, 'source_pallet_name': allocation.source_package_id.display_name or _('Loose Goods'), 'source_barcode': allocation.source_package_id.barcode or False, 'product_lines': {}})
            product_data = source_pallet_data['product_lines'].setdefault(allocation.product_id.id, {'product_id': allocation.product_id.id, 'product_name': allocation.product_id.display_name, 'product_barcode': allocation.product_id.barcode, 'tracking': allocation.product_id.tracking, 'quantity': 0.0, 'source_allocation_lines': [], 'tracking_lines': []})
            allocation_data = {'id': allocation.id, 'source_package_id': allocation.source_package_id.id, 'source_pallet_name': allocation.source_package_id.display_name, 'source_barcode': allocation.source_package_id.barcode, 'lot_id': allocation.lot_id.id, 'lot_name': allocation.lot_id.name or '', 'quantity': allocation.quantity, 'handling_type': allocation.handling_type}
            product_data['quantity'] += allocation.quantity
            product_data['source_allocation_lines'].append(allocation_data)
            if allocation.product_id.tracking in ('lot', 'serial'):
                product_data['tracking_lines'].append(allocation_data)
            assigned_quantity += allocation.quantity
        transport_pallet_data = []
        for pallet_data in transport_pallets.values():
            for source_pallet_data in pallet_data['source_pallets'].values():
                source_pallet_data['product_lines'] = list(source_pallet_data['product_lines'].values())
            pallet_data['source_pallets'] = list(pallet_data['source_pallets'].values())
            transport_pallet_data.append(pallet_data)
        move_lines = palletization.get_picking_move_lines() if palletization else self.env['stock.move.line']
        total_quantity = sum(move_lines.mapped('quantity'))
        unassigned_pallets = {}
        for move_line in move_lines:
            remaining_quantity = self.get_vas_outbound_palletization_remaining_quantity(palletization, move_line)
            if remaining_quantity > 0:
                pallet_data = unassigned_pallets.setdefault(move_line.package_id.id or 0, {'id': move_line.package_id.id or False, 'source_package_id': move_line.package_id.id or False, 'source_pallet_name': move_line.package_id.display_name or _('Loose Goods'), 'source_barcode': move_line.package_id.barcode or False, 'product_lines': {}})
                product_data = pallet_data['product_lines'].setdefault(move_line.product_id.id, {'product_id': move_line.product_id.id, 'product_name': move_line.product_id.display_name, 'product_barcode': move_line.product_id.barcode, 'tracking': move_line.product_id.tracking, 'quantity': 0.0, 'tracking_lines': []})
                product_data['quantity'] += remaining_quantity
                if move_line.product_id.tracking in ('lot', 'serial'):
                    product_data['tracking_lines'].append({'id': move_line.id, 'lot_id': move_line.lot_id.id or False, 'lot_name': move_line.lot_id.name or '', 'quantity': remaining_quantity})
        unassigned_lines = []
        for pallet_data in unassigned_pallets.values():
            pallet_data['product_lines'] = list(pallet_data['product_lines'].values())
            unassigned_lines.append(pallet_data)
        return {'palletization': {'id': palletization.id, 'name': palletization.name, 'state': palletization.state} if palletization else False, 'current_destination_pallet': {'id': destination_package.id, 'name': destination_package.display_name, 'barcode': destination_package.barcode} if destination_package else False, 'current_source_pallet': {'id': source_package.id, 'name': source_package.display_name, 'barcode': source_package.barcode} if source_package else False, 'current_product': {'id': product.id, 'name': product.display_name, 'barcode': product.barcode, 'tracking': product.tracking} if product else False, 'current_lot': {'id': lot.id, 'name': lot.name} if lot else False, 'transport_pallets': transport_pallet_data, 'unassigned_lines': unassigned_lines, 'summary': {'total_quantity': total_quantity, 'assigned_quantity': assigned_quantity, 'unassigned_quantity': total_quantity - assigned_quantity}, 'last_scan': {'barcode': current.get('barcode', False), 'message': message}}

    @api.model
    def update_vas_outbound_palletization_line(self, palletization_id, line_id, quantity, handling_type, destination_code=False, destination_package_id=False):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id, vas_outbound_palletization_barcode=destination_code)
        line_model = self.env['wd.vas.outbound.palletization.line']
        line_ids = line_model.sudo().search([('id', '=', line_id), ('palletization_id', '=', palletization.id)], limit=1).ids
        line = line_model.browse(line_ids)
        if not line:
            return self.build_vas_outbound_palletization_result(False, _('Palletization allocation was not found.'))
        line.check_access_rights('write')
        line.check_access_rule('write')
        destination_package = self.get_outgoing_package_from_barcode(destination_code) if destination_code else self.env['stock.quant.package'].browse(self.env['stock.quant.package'].sudo().search([('id', '=', destination_package_id)], limit=1).ids)
        scan_quantity = self.parse_outgoing_quantity(quantity)
        if not scan_quantity or not destination_package or handling_type not in ('palletize', 'direct_outbound'):
            return self.build_vas_outbound_palletization_result(False, _('Enter a valid quantity, handling type, and destination pallet.'))
        try:
            line.write({'quantity': scan_quantity, 'destination_package_id': destination_package.id, 'handling_type': handling_type})
        except UserError as error:
            return self.build_vas_outbound_palletization_result(False, str(error))
        return self.build_vas_outbound_palletization_result(True, _('Palletization allocation updated.'), 'scan_product', {'destination_package_id': line.destination_package_id.id, 'product_id': line.product_id.id, 'lot_id': line.lot_id.id, 'lot_name': line.lot_id.name or False, 'quantity': line.quantity})

    @api.model
    def remove_vas_outbound_palletization_allocations(self, palletization_id, destination_package_id, allocation_line_ids):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id)
        line_model = self.env['wd.vas.outbound.palletization.line']
        package_model = self.env['stock.quant.package']
        line_ids = sorted(set(allocation_line_ids or [])) if isinstance(allocation_line_ids, (list, tuple)) else []
        destination_package_ids = package_model.sudo().search([('id', '=', destination_package_id)], limit=1).ids
        destination_package = package_model.browse(destination_package_ids)
        if not line_ids:
            return self.build_vas_outbound_palletization_result(False, _('Choose at least one palletization allocation.'))
        allocations = line_model.browse(line_model.sudo().search([('id', 'in', line_ids), ('palletization_id', '=', palletization.id), ('destination_package_id', '=', destination_package.id)], order='id').ids)
        if len(allocations) != len(line_ids):
            return self.build_vas_outbound_palletization_result(False, _('Some palletization allocations do not belong to this destination pallet.'))
        allocations.check_access_rights('unlink')
        allocations.check_access_rule('unlink')
        try:
            allocations.unlink()
        except UserError as error:
            return self.build_vas_outbound_palletization_result(False, str(error))
        return self.build_vas_outbound_palletization_result(True, _('Palletization allocations removed.'), 'scan_product', {'destination_package_id': destination_package.id})

    @api.model
    def action_validate_vas_outbound_palletization(self, palletization_id):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id)
        palletization.check_access_rights('write')
        palletization.check_access_rule('write')
        try:
            palletization.action_validate_palletization()
        except UserError as error:
            return self.build_vas_outbound_palletization_result(False, str(error))
        return self.build_vas_outbound_palletization_result(True, _('Palletization validated.'), 'validated')

    @api.model
    def can_vas_outbound_palletization_direct(self, palletization, package):
        move_lines = self.get_vas_outbound_palletization_move_lines(palletization, package.id)
        if not move_lines or any(self.get_vas_outbound_palletization_remaining_quantity(palletization, line) != line.quantity for line in move_lines):
            return False, _('This source pallet already has palletization allocations.')
        stock_data = self.get_package_stock_set(package)
        if not stock_data['lines']:
            return False, _('No internal stock was found for this pallet.')
        if len(stock_data['location_ids']) != 1:
            return False, _('Pallet stock is split across multiple locations.')
        if self.has_untracked_serial_stock(stock_data['quants']):
            return False, _('This pallet contains serial-tracked stock without serial numbers.')
        stock_lines = stock_data['lines']
        demand_lines = self.get_package_demand_set(move_lines)
        if set(stock_lines) != set(demand_lines):
            return False, _('Pallet stock does not exactly match the outbound demand.')
        for key, stock_line in stock_lines.items():
            rounding = stock_line['product'].uom_id.rounding
            if float_compare(stock_line['quantity'], demand_lines[key]['quantity'], precision_rounding=rounding) != 0:
                return False, _('Pallet quantity does not exactly match the outbound demand.')
        return True, _('All stock on this source pallet is covered by the current outbound.')

    @api.model
    def ensure_vas_outbound_palletization_destination(self, palletization, package):
        error = palletization.get_reusable_destination_error(package)
        if error:
            raise UserError(_(error))
        return True

    @api.model
    def process_vas_outbound_palletization_source_scan(self, code, palletization_id, destination_package_id=False):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id, vas_outbound_palletization_barcode=code)
        package_model = self.env['stock.quant.package']
        destination_package_ids = package_model.sudo().search([('id', '=', destination_package_id)], limit=1).ids if destination_package_id else []
        destination_package = package_model.browse(destination_package_ids)
        next_step = 'scan_product' if destination_package else 'scan_destination_or_direct_outbound'
        context = {'destination_package_id': destination_package.id} if destination_package else {}
        if palletization.state not in ('pending', 'in_progress'):
            return self.build_vas_outbound_palletization_result(False, _('Reset palletization before scanning again.'), next_step, context)
        package = self.get_outgoing_package_from_barcode(code)
        if not package:
            return self.build_vas_outbound_palletization_result(False, _('Scan an initial pallet barcode. Scan products only after selecting a destination.'), next_step, context)
        package = self.env['stock.quant.package'].browse(package.id)
        if package.is_vas_transport_pallet:
            if package.vas_outbound_palletization_id != palletization:
                try:
                    package.action_reserve_vas_transport_pallet(palletization)
                except UserError as error:
                    return self.build_vas_outbound_palletization_result(False, str(error), 'scan_destination_or_direct_outbound')
            return self.build_vas_outbound_palletization_result(True, _('Destination transport pallet %s selected.') % package.display_name, 'scan_product', {'destination_package_id': package.id})
        move_lines = self.get_vas_outbound_palletization_move_lines(palletization, package.id)
        can_clear, message = self.can_vas_outbound_palletization_direct(palletization, package)
        if can_clear and any(line.outbound_charge_billing_object == 'pallet' for line in move_lines):
            return self.action_vas_outbound_palletization_use_as_destination(palletization.id, package.id, destination_package.id)
        try:
            self.ensure_vas_outbound_palletization_destination(palletization, package)
        except UserError as error:
            return self.build_vas_outbound_palletization_result(False, str(error), next_step, context)
        return self.build_vas_outbound_palletization_result(True, _('Pallet %s is cleared by this outbound and selected as the destination.') % package.display_name, 'scan_product', {'destination_package_id': package.id})

    @api.model
    def process_vas_outbound_palletization_product_scan(self, code, palletization_id, destination_package_id=False):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id, vas_outbound_palletization_barcode=code)
        if self.get_outgoing_package_from_barcode(code):
            return self.process_vas_outbound_palletization_destination_scan(code, palletization.id)
        if not destination_package_id:
            return self.build_vas_outbound_palletization_result(False, _('Select a destination pallet before scanning products.'), 'scan_destination_or_direct_outbound')
        products = self.get_outgoing_product_from_barcode(code)
        if len(products) != 1:
            return self.build_vas_outbound_palletization_result(False, _('Product barcode is not unique or was not found.'), 'scan_product', {'destination_package_id': destination_package_id})
        move_lines = self.get_vas_outbound_palletization_available_move_lines(palletization, product_id=products.id)
        if not move_lines:
            return self.build_vas_outbound_palletization_result(False, _('The product has no remaining picked quantity on this outbound.'), 'scan_product', {'destination_package_id': destination_package_id})
        next_step = 'scan_serial' if products.tracking == 'serial' else 'scan_lot' if products.tracking == 'lot' else 'input_quantity'
        return self.build_vas_outbound_palletization_result(True, _('Product %s selected.') % products.display_name, next_step, {'destination_package_id': destination_package_id, 'product_id': products.id, 'product_name': products.display_name})

    @api.model
    def create_vas_outbound_palletization_allocations(self, palletization, product_id, lot_id, quantity, destination_package_id):
        package_model = self.env['stock.quant.package']
        destination_package_ids = package_model.sudo().search([('id', '=', destination_package_id)], limit=1).ids
        destination_package = package_model.browse(destination_package_ids)
        if not destination_package:
            raise UserError(_('Select a destination pallet.'))
        self.ensure_vas_outbound_palletization_destination(palletization, destination_package)
        move_lines = self.get_vas_outbound_palletization_available_move_lines(palletization, product_id=product_id, lot_id=lot_id)
        remaining_quantity = self.parse_outgoing_quantity(quantity)
        values_list = []
        for move_line in move_lines:
            available_quantity = self.get_vas_outbound_palletization_remaining_quantity(palletization, move_line)
            allocated_quantity = min(available_quantity, remaining_quantity)
            if allocated_quantity > 0:
                values_list.append({'palletization_id': palletization.id, 'source_move_line_id': move_line.id, 'quantity': allocated_quantity, 'destination_package_id': destination_package.id, 'handling_type': 'palletize'})
                remaining_quantity -= allocated_quantity
            if remaining_quantity <= 0:
                break
        if remaining_quantity > 0:
            raise UserError(_('Quantity exceeds the remaining picked quantity.'))
        self.env['wd.vas.outbound.palletization.line'].create(values_list)
        return destination_package

    @api.model
    def get_vas_outbound_palletization_next_step_after_allocation(self, palletization, destination_package_id, product_id=False):
        move_lines = palletization.get_picking_move_lines()
        if move_lines and not any(self.get_vas_outbound_palletization_remaining_quantity(palletization, line) > 0 for line in move_lines):
            return 'validate', {'destination_package_id': destination_package_id}
        product = self.env['product.product'].browse(product_id)
        if product and product.tracking in ('lot', 'serial') and self.get_vas_outbound_palletization_available_move_lines(palletization, product_id=product.id):
            next_step = 'scan_serial' if product.tracking == 'serial' else 'scan_lot'
            return next_step, {'destination_package_id': destination_package_id, 'product_id': product.id}
        return ('scan_product', {'destination_package_id': destination_package_id}) if destination_package_id else ('scan_destination_or_direct_outbound', {})

    @api.model
    def process_vas_outbound_palletization_lot_scan(self, code, palletization_id, product_id, destination_package_id=False):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id, vas_outbound_palletization_barcode=code)
        if self.get_outgoing_package_from_barcode(code):
            destination_result = self.process_vas_outbound_palletization_destination_scan(code, palletization.id)
            if not destination_result.get('success'):
                return self.build_vas_outbound_palletization_result(False, destination_result.get('message'), 'scan_serial' if self.env['product.product'].browse(product_id).tracking == 'serial' else 'scan_lot', {'destination_package_id': destination_package_id, 'product_id': product_id})
            destination_id = destination_result['current']['destination_package_id']
            next_step, context = self.get_vas_outbound_palletization_next_step_after_allocation(palletization, destination_id, product_id)
            if next_step in ('scan_lot', 'scan_serial'):
                context['product_id'] = product_id
            return self.build_vas_outbound_palletization_result(True, destination_result.get('message'), next_step, context)
        if not destination_package_id:
            return self.build_vas_outbound_palletization_result(False, _('Select a destination pallet before scanning lots or serial numbers.'), 'scan_destination_or_direct_outbound')
        lot_model = self.env['stock.lot']
        product = self.env['product.product'].browse(product_id)
        next_step = 'scan_serial' if product.tracking == 'serial' else 'scan_lot'
        scanned_products = self.get_outgoing_product_from_barcode(code)
        if len(scanned_products) == 1:
            scanned_product = scanned_products
            if not self.get_vas_outbound_palletization_available_move_lines(palletization, product_id=scanned_product.id):
                return self.build_vas_outbound_palletization_result(False, _('The scanned product has no remaining picked quantity on this outbound.'), next_step, {'destination_package_id': destination_package_id, 'product_id': product_id})
            scanned_next_step = 'scan_serial' if scanned_product.tracking == 'serial' else 'scan_lot' if scanned_product.tracking == 'lot' else 'input_quantity'
            return self.build_vas_outbound_palletization_result(True, _('Product %s selected.') % scanned_product.display_name, scanned_next_step, {'destination_package_id': destination_package_id, 'product_id': scanned_product.id})
        lot_ids = lot_model.sudo().search([('name', '=', code), ('product_id', '=', product_id)], limit=1).ids
        lot = lot_model.browse(lot_ids)
        if not lot or not self.get_vas_outbound_palletization_available_move_lines(palletization, product_id=product_id, lot_id=lot.id):
            return self.build_vas_outbound_palletization_result(False, _('Lot or serial number was not found on the remaining picked goods.'), next_step, {'destination_package_id': destination_package_id, 'product_id': product_id})
        if lot.product_id.tracking == 'serial':
            try:
                destination_package = self.create_vas_outbound_palletization_allocations(palletization, product_id, lot.id, 1.0, destination_package_id)
            except UserError as error:
                return self.build_vas_outbound_palletization_result(False, str(error), next_step, {'destination_package_id': destination_package_id, 'product_id': product_id, 'lot_id': lot.id, 'lot_name': lot.name, 'tracking_number': lot.name})
            next_step, current = self.get_vas_outbound_palletization_next_step_after_allocation(palletization, destination_package.id, product_id)
            return self.build_vas_outbound_palletization_result(True, _('Serial number %s assigned to destination pallet %s.') % (lot.name, destination_package.display_name), next_step, current)
        return self.build_vas_outbound_palletization_result(True, _('Lot or serial number %s selected.') % lot.name, 'input_quantity', {'destination_package_id': destination_package_id, 'product_id': product_id, 'lot_id': lot.id, 'lot_name': lot.name})

    @api.model
    def process_vas_outbound_palletization_quantity(self, palletization_id, product_id, lot_id, quantity, destination_package_id=False):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id, vas_outbound_palletization_barcode=str(quantity))
        if not destination_package_id:
            return self.build_vas_outbound_palletization_result(False, _('Select a destination pallet before entering quantities.'), 'scan_destination_or_direct_outbound')
        scan_quantity = self.parse_outgoing_quantity(quantity)
        move_lines = self.get_vas_outbound_palletization_available_move_lines(palletization, product_id=product_id, lot_id=lot_id)
        if not scan_quantity or not move_lines:
            return self.build_vas_outbound_palletization_result(False, _('Enter a valid remaining quantity.'), 'input_quantity', {'destination_package_id': destination_package_id, 'product_id': product_id, 'lot_id': lot_id})
        available_quantity = sum(self.get_vas_outbound_palletization_remaining_quantity(palletization, line) for line in move_lines)
        rounding = move_lines[:1].product_uom_id.rounding or move_lines[:1].product_id.uom_id.rounding
        if float_compare(scan_quantity, available_quantity, precision_rounding=rounding) > 0:
            return self.build_vas_outbound_palletization_result(False, _('Quantity exceeds the remaining picked quantity.'), 'input_quantity', {'destination_package_id': destination_package_id, 'product_id': product_id, 'lot_id': lot_id})
        if move_lines[:1].product_id.tracking == 'serial' and float_compare(scan_quantity, 1.0, precision_rounding=rounding) != 0:
            return self.build_vas_outbound_palletization_result(False, _('A serial number quantity must be exactly one.'), 'input_quantity', {'destination_package_id': destination_package_id, 'product_id': product_id, 'lot_id': lot_id})
        try:
            destination_package = self.create_vas_outbound_palletization_allocations(palletization, product_id, lot_id, scan_quantity, destination_package_id)
        except UserError as error:
            return self.build_vas_outbound_palletization_result(False, str(error), 'input_quantity', {'destination_package_id': destination_package_id, 'product_id': product_id, 'lot_id': lot_id})
        next_step, current = self.get_vas_outbound_palletization_next_step_after_allocation(palletization, destination_package.id, product_id)
        return self.build_vas_outbound_palletization_result(True, _('Palletization allocation recorded.'), next_step, current)

    @api.model
    def process_vas_outbound_palletization_destination_scan(self, code, palletization_id):
        return self.process_vas_outbound_palletization_source_scan(code, palletization_id)

    @api.model
    def action_vas_outbound_palletization_direct(self, palletization_id, source_package_id, destination_package_id=False):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id)
        package_model = self.env['stock.quant.package']
        package_ids = package_model.sudo().search([('id', '=', source_package_id)], limit=1).ids
        package = package_model.browse(package_ids)
        can_direct, message = self.can_vas_outbound_palletization_direct(palletization, package)
        if not can_direct:
            return self.build_vas_outbound_palletization_result(False, message, 'scan_destination_or_direct_outbound')
        move_lines = self.get_vas_outbound_palletization_move_lines(palletization, package.id)
        if not move_lines or not any(line.outbound_charge_billing_object == 'pallet' for line in move_lines):
            return self.build_vas_outbound_palletization_result(False, _('Only a whole pallet can be marked for direct outbound.'), 'scan_destination_or_direct_outbound')
        self.env['wd.vas.outbound.palletization.line'].create([{'palletization_id': palletization.id, 'source_move_line_id': move_line.id, 'quantity': move_line.quantity, 'destination_package_id': package.id, 'handling_type': 'direct_outbound'} for move_line in move_lines])
        next_step, current = self.get_vas_outbound_palletization_next_step_after_allocation(palletization, destination_package_id)
        return self.build_vas_outbound_palletization_result(True, _('Whole pallet marked for direct outbound.'), next_step, current)

    @api.model
    def action_vas_outbound_palletization_use_as_destination(self, palletization_id, source_package_id, destination_package_id=False):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id)
        package_model = self.env['stock.quant.package']
        package_ids = package_model.sudo().search([('id', '=', source_package_id)], limit=1).ids
        package = package_model.browse(package_ids)
        move_lines = self.get_vas_outbound_palletization_move_lines(palletization, package.id)
        can_clear, message = self.can_vas_outbound_palletization_direct(palletization, package)
        if not can_clear:
            return self.build_vas_outbound_palletization_result(False, message, 'scan_destination_or_direct_outbound')
        if not move_lines or not any(line.outbound_charge_billing_object == 'pallet' for line in move_lines):
            return self.build_vas_outbound_palletization_result(False, _('Only a whole pallet can be selected through the whole-pallet choice.'), 'scan_destination_or_direct_outbound')
        try:
            self.ensure_vas_outbound_palletization_destination(palletization, package)
        except UserError as error:
            return self.build_vas_outbound_palletization_result(False, str(error), 'scan_destination_or_direct_outbound')
        self.env['wd.vas.outbound.palletization.line'].create([{'palletization_id': palletization.id, 'source_move_line_id': move_line.id, 'quantity': move_line.quantity, 'destination_package_id': package.id, 'handling_type': 'direct_outbound'} for move_line in move_lines])
        next_step, current = self.get_vas_outbound_palletization_next_step_after_allocation(palletization, package.id)
        return self.build_vas_outbound_palletization_result(True, _('Whole pallet %s selected as the destination.') % package.display_name, next_step, current)

    @api.model
    def action_vas_outbound_palletization_group_whole(self, palletization_id, source_package_id, destination_code=False, destination_package_id=False, confirmed=True):
        palletization = self.get_vas_outbound_palletization(palletization_id)
        self = self.with_context(vas_outbound_palletization_id=palletization.id, vas_outbound_palletization_barcode=destination_code)
        package_model = self.env['stock.quant.package']
        source_package_ids = package_model.sudo().search([('id', '=', source_package_id)], limit=1).ids
        source_package = package_model.browse(source_package_ids)
        if not source_package:
            return self.build_vas_outbound_palletization_result(False, _('Scan a valid whole pallet.'), 'scan_destination_or_direct_outbound')
        move_lines = self.get_vas_outbound_palletization_move_lines(palletization, source_package.id)
        can_group, message = self.can_vas_outbound_palletization_direct(palletization, source_package)
        if not can_group or not move_lines or not any(line.outbound_charge_billing_object == 'pallet' for line in move_lines):
            return self.build_vas_outbound_palletization_result(False, message if not can_group else _('This choice is only available for a whole pallet.'), 'scan_destination_or_direct_outbound')
        try:
            self.ensure_vas_outbound_palletization_destination(palletization, source_package)
        except UserError as error:
            return self.build_vas_outbound_palletization_result(False, str(error), 'scan_destination_or_direct_outbound')
        self.env['wd.vas.outbound.palletization.line'].create([{'palletization_id': palletization.id, 'source_move_line_id': move_line.id, 'quantity': move_line.quantity, 'destination_package_id': source_package.id, 'handling_type': 'direct_outbound'} for move_line in move_lines])
        next_step, current = self.get_vas_outbound_palletization_next_step_after_allocation(palletization, source_package.id)
        return self.build_vas_outbound_palletization_result(True, _('Whole pallet %s selected as the destination.') % source_package.display_name, next_step, current)
