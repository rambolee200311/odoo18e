import json
from datetime import timedelta

import requests

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare
class OutboundOrderStatusHoymilesLimit(models.Model):
    _inherit = 'world.depot.outbound.order'

    status_to_confirmed_click_time=fields.Datetime(string='Status to Confirmed Click Time', copy=False, index=True)
    status_to_pick_finished_click_time=fields.Datetime(string='Status to Pick Finished Click Time', copy=False, index=True)
    outbound_pack_sync_click_time=fields.Datetime(string='Outbound Pack Sync Click Time', copy=False, index=True)
    logistics_info_sync_click_time=fields.Datetime(string='Logistics Info Sync Click Time', copy=False, index=True)
    outbound_result_sync_click_time=fields.Datetime(string='Outbound Result Sync Click Time', copy=False, index=True)
    blind_clearance_result_sync = fields.Boolean(string='Blind Clearance Result Sync', copy=False)
    picking_Out_date = fields.Datetime(string='Outbound Date', readonly=False, copy=False, help='Date when the stock delivery was validated or manually confirmed for blind clearance result sync.')

    def get_hoymiles_success_log(self, request_source, ws_op_order_no):
        for order in self:
            if not order.reference or not ws_op_order_no:
                continue
            log_env = order.env['hoymiles.api.logs'].sudo()
            log_list = log_env.search([('request_source', '=', request_source), ('request_data', 'ilike', order.reference or ''),('request_data', 'ilike', ws_op_order_no), ('response_data', 'ilike', 'failed')], order='id desc', limit=20)
            for log in log_list:
                try:
                    request_data = json.loads(log.request_data or '{}')
                    response_data = json.loads(log.response_data or '{}')
                except Exception:
                    continue
                #if request_data.get('reference') == order.reference and response_data.get('failed') is False:
                if request_data.get('reference') == order.reference and request_data.get(
                        'wsOpOrderNo') == ws_op_order_no and response_data.get('failed') is False:
                    return log
        return False

    def check_hoymiles_click_time(self, click_time_field, lock_key):
        for order in self:
            now_time = fields.Datetime.now()
            order.env.cr.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", [order.id, lock_key])
            if not order.env.cr.fetchone()[0]:
                raise UserError("正在回传，请勿重复点击。")
            order.invalidate_recordset([click_time_field])
            limit_time = order[click_time_field] + timedelta(minutes=1) if order[click_time_field] else False
            if limit_time and limit_time > now_time:
                wait_seconds = int((limit_time - now_time).total_seconds())
                raise UserError(f"请勿重复点击，{wait_seconds} 秒后再试。")
            order.write({click_time_field: now_time})
        return True

    # 拣货出库sn提前检查是否验证, 因为要传sn, 过去
    def check_hoymiles_outbound_pack_sn(self):
        for order in self:
            order_sudo = order.sudo()
            if order.project.outbound_palletization_enabled:
                outbound_picking_list = (order.whole_pallet_picking_id | order.partial_pallet_picking_id).exists()
                if outbound_picking_list:
                    pending_picking_list = outbound_picking_list.filtered(lambda picking: picking.outbound_preparation_state != 'prepared')
                    if pending_picking_list:
                        raise UserError("All whole-pallet and partial-pallet pickings must be prepared before syncing Outbound Pack: %s" % ', '.join(pending_picking_list.mapped('name')))
                elif not order_sudo.picking_PICK or order_sudo.picking_PICK.outbound_preparation_state != 'prepared':
                    raise UserError("Outbound picking must be prepared before syncing Outbound Pack.")
            else:
                outbound_picking_list = order.get_hoymiles_outbound_sync_picking_list()
            if not outbound_picking_list:
                if not order_sudo.picking_PICK:
                    raise UserError("请先生成拣货出库单。")
                if not order.project.outbound_palletization_enabled and order_sudo.picking_PICK.state != 'done':
                    raise UserError("拣货出库单未验证，不能回传 SN。")

            serial_line_list = order_sudo.outbound_order_product_ids.filtered(
                lambda line: line.product_id.tracking == 'serial')
            if not serial_line_list:
                continue

            move_env = order.env['stock.move'].sudo()
            if outbound_picking_list:
                move_list = move_env.search([('picking_id', 'in', outbound_picking_list.ids), ('product_id.tracking', '=', 'serial')])
            elif order.project.outbound_palletization_enabled:
                move_list = move_env.search([('picking_id', '=', order_sudo.picking_PICK.id), ('product_id.tracking', '=', 'serial')])
            else:
                move_list = move_env.search(
                    [('picking_id.outbound_order_id', '=', order.id), ('picking_id.state', '=', 'done'),
                     ('product_id.tracking', '=', 'serial')])
            if not move_list:
                raise UserError("拣货出库单没有找到已验证的 SN 产品移动明细。")

            for move in move_list:
                rounding = move.product_uom.rounding or move.product_id.uom_id.rounding or 1.0
                serial_name_list = []
                for move_line in move.move_line_ids:
                    qty = move_line.quantity or 0.0
                    if float_compare(qty, 0.0, precision_rounding=rounding) <= 0:
                        continue
                    serial_name = move_line.lot_id.name or ''
                    if not serial_name:
                        raise UserError("产品 %s 存在未填写 SN 的拣货明细。" % move.product_id.display_name)
                    if float_compare(qty, 1.0, precision_rounding=rounding) != 0:
                        raise UserError("产品 %s 是 SN 产品，每个 SN 明细数量必须是 1。" % move.product_id.display_name)
                    serial_name_list.append(serial_name)

                move_qty = move.product_uom_qty
                if float_compare(move_qty, len(serial_name_list), precision_rounding=rounding) != 0:
                    raise UserError("产品 %s SN 数量和拣货数量不一致，拣货数量：%s，SN 数量：%s。" % (
                    move.product_id.display_name, move_qty, len(serial_name_list)))
                if len(serial_name_list) != len(set(serial_name_list)):
                    raise UserError("产品 %s 存在重复 SN，请检查后再回传。" % move.product_id.display_name)


    # 出库结果回传,提前检查数量是否一致
    def check_hoymiles_outbound_result_quantity(self):
        for order in self:
            order_sudo = order.sudo()
            picking_env = order.env['stock.picking'].sudo()
            product_env = order.env['product.product'].sudo()
            outbound_list = order.get_hoymiles_outbound_sync_picking_list()
            if not outbound_list:
                pick_list = picking_env.search([('outbound_order_id', '=', order.id), ('state', '!=', 'cancel')])
                if not pick_list:
                    raise UserError("未找到拣货出库单，不能回传出库结果。")
                for pick in pick_list:
                    current_outbound_list = picking_env.search([
                        ('origin', '=', pick.name),
                        ('picking_type_code', '=', 'outgoing'),
                        ('state', '!=', 'cancel'),
                    ])
                    if not current_outbound_list:
                        current_outbound_list = pick.move_ids.move_dest_ids.picking_id.filtered(
                            lambda picking: picking.picking_type_code == 'outgoing' and picking.state != 'cancel'
                        )
                    if not current_outbound_list:
                        current_outbound_list = picking_env.search([
                            ('picking_type_code', '=', 'outgoing'),
                            ('state', '!=', 'cancel'),
                            ('move_ids.move_orig_ids.picking_id', '=', pick.id),
                        ])
                    outbound_list |= current_outbound_list
            if not outbound_list:
                raise UserError("未找到关联的出库交货单，不能回传出库结果。")


            expect_qty_dict = {}
            actual_qty_dict = {}

            for line in order_sudo.outbound_order_product_ids:
                if not line.product_id:
                    continue
                product_id = line.product_id.id
                expect_qty_dict[product_id] = expect_qty_dict.get(product_id, 0.0) + (line.quantity or 0.0)

            for move in outbound_list.move_ids.filtered(lambda move: move.state != 'cancel' and move.product_id):
                product_id = move.product_id.id
                qty = move.quantity or 0.0
                if move.product_uom and move.product_id.uom_id:
                    qty = move.product_uom._compute_quantity(qty, move.product_id.uom_id)
                actual_qty_dict[product_id] = actual_qty_dict.get(product_id, 0.0) + qty

            error_list = []
            for product_id in set(expect_qty_dict) | set(actual_qty_dict):
                product = product_env.browse(product_id)
                rounding = product.uom_id.rounding or 1.0
                expect_qty = expect_qty_dict.get(product_id, 0.0)
                actual_qty = actual_qty_dict.get(product_id, 0.0)
                if float_compare(expect_qty, actual_qty, precision_rounding=rounding) != 0:
                    error_list.append("%s：订单数量 %s，实际出库数量 %s" % (product.display_name, expect_qty, actual_qty))

            if error_list:
                raise UserError("出库结果回传数量不一致：\n%s" % "\n".join(error_list))

    def action_set_status_to_confirmed(self):
        for order in self:
            if order.project and (order.project.name or '').lower() == 'hoymiles':
                if order.set_status_to_confirmed:
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': 'Start Operation 已回传成功，请勿重复回传。', 'type': 'warning', 'sticky': False}}
                success_log = order.get_hoymiles_success_log('Outbound Order Start Operation', order.billno or '')
                if success_log:
                    order.write({'set_status_to_confirmed': True, 'set_status_to_confirmed_time': success_log.request_time or fields.Datetime.now(), 'status_to_confirmed_error_msg': False})
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': '已根据成功日志修正 Start Operation 状态，请勿重复回传。', 'type': 'success', 'sticky': False,'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},}}
                order.check_hoymiles_click_time('status_to_confirmed_click_time', 180101)
        return super().action_set_status_to_confirmed()

    def action_set_status_to_pick_finished(self):
        for order in self:
            if order.project and (order.project.name or '').lower() == 'hoymiles':
                if order.set_status_to_pick_finished:
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': 'Pick Finished 已回传成功，请勿重复回传。', 'type': 'warning', 'sticky': False}}
                if order.project.outbound_palletization_enabled:
                    outbound_picking_list = (order.whole_pallet_picking_id | order.partial_pallet_picking_id).exists()
                    if outbound_picking_list:
                        pending_picking_list = outbound_picking_list.filtered(lambda picking: picking.outbound_preparation_state != 'prepared')
                        if pending_picking_list:
                            raise UserError("All whole-pallet and partial-pallet pickings must be prepared before syncing Pick Finished: %s" % ', '.join(pending_picking_list.mapped('name')))
                    elif not order.picking_PICK or order.picking_PICK.outbound_preparation_state != 'prepared':
                        raise UserError("Outbound picking must be prepared before syncing Pick Finished.")
                else:
                    outbound_picking_list = order.get_hoymiles_outbound_sync_picking_list()
                ws_op_order_no = ','.join(outbound_picking_list.mapped('name')) if outbound_picking_list else order.billno or ''
                success_log = order.get_hoymiles_success_log('Outbound Order Pick Finished', ws_op_order_no)
                if success_log:
                    order.write({'set_status_to_pick_finished': True, 'set_status_to_pick_finished_time': success_log.request_time or fields.Datetime.now(), 'status_to_pick_finished_error_msg': False})
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': '已根据成功日志修正 Pick Finished 状态，请勿重复回传。', 'type': 'success', 'sticky': False,'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},}}
                order.check_hoymiles_click_time('status_to_pick_finished_click_time', 180102)
        return super().action_set_status_to_pick_finished()

    def action_set_outbound_pack_sync(self):
        for order in self:
            if order.project and (order.project.name or '').lower() == 'hoymiles':
                if order.set_outbound_pack_sync:
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': 'Outbound Pack 已回传成功，请勿重复回传。', 'type': 'warning', 'sticky': False}}
                if order.project.outbound_palletization_enabled:
                    outbound_picking_list = (order.whole_pallet_picking_id | order.partial_pallet_picking_id).exists()
                    if outbound_picking_list:
                        pending_picking_list = outbound_picking_list.filtered(lambda picking: picking.outbound_preparation_state != 'prepared')
                        if pending_picking_list:
                            raise UserError("All whole-pallet and partial-pallet pickings must be prepared before syncing Outbound Pack: %s" % ', '.join(pending_picking_list.mapped('name')))
                    elif not order.picking_PICK or order.picking_PICK.outbound_preparation_state != 'prepared':
                        raise UserError("Outbound picking must be prepared before syncing Outbound Pack.")
                else:
                    outbound_picking_list = order.get_hoymiles_outbound_sync_picking_list()
                if outbound_picking_list:
                    ws_op_order_no = ','.join(outbound_picking_list.mapped('name'))
                else:
                    legacy_picking = order.sudo().picking_PICK
                    ws_op_order_no = legacy_picking.name if legacy_picking else ''
                success_log = order.get_hoymiles_success_log('Outbound Pack', ws_op_order_no)
                if success_log:
                    order.write({'set_outbound_pack_sync': True, 'set_outbound_pack_sync_time': success_log.request_time or fields.Datetime.now(), 'outbound_pack_sync_error_msg': False})
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': '已根据成功日志修正 Outbound Pack 状态，请勿重复回传。', 'type': 'success', 'sticky': False,'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},}}
                pack_list = order.sudo().outbound_order_pack_ids
                if not pack_list:
                    raise UserError("请先维护打包信息。")
                if order.hoymiles_send_serials:
                    order.check_hoymiles_outbound_pack_sn()

                order.check_hoymiles_click_time('outbound_pack_sync_click_time', 180103)
        return super().action_set_outbound_pack_sync()

    def action_set_logistics_info_sync(self):
        for order in self:
            if order.project and (order.project.name or '').lower() == 'hoymiles':
                if order.set_logistics_info_sync:
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': 'Logistics Info 已回传成功，请勿重复回传。', 'type': 'warning', 'sticky': False,'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},}}
                success_log = order.get_hoymiles_success_log('Logistics Info', order.billno or '')
                if success_log:
                    order.write({'set_logistics_info_sync': True, 'set_logistics_info_sync_time': success_log.request_time or fields.Datetime.now(), 'logistics_info_sync_error_msg': False})
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': '已根据成功日志修正 Logistics Info 状态，请勿重复回传。', 'type': 'success', 'sticky': False}}
                order.check_hoymiles_click_time('logistics_info_sync_click_time', 180104)
        return super().action_set_logistics_info_sync()

    def action_set_blind_clearance_outbound_result_sync(self):
        cancelled_log_model = self.env['blind.stock.count.cancelled.picking.log'].sudo()
        picking_model = self.env['stock.picking'].sudo()
        api_log_model = self.env['hoymiles.api.logs']
        api_url_model = self.env['hoymiles.api.urls'].sudo()
        for order in self:
            if order.set_outbound_result_sync:
                raise UserError('Outbound Result has already been synced.')
            if not order.actual_outbound_datetime:
                raise UserError('Enter the Actual Outbound Datetime before syncing the blind clearance result.')
            source_pickings = picking_model.search([('outbound_order_id', '=', order.id)])
            linked_outbound_pickings = picking_model.search([('picking_type_code', '=', 'outgoing'), ('state', '=', 'cancel'), '|', '|', ('outbound_order_id', '=', order.id), ('origin', 'in', source_pickings.mapped('name')), ('move_ids.move_orig_ids.picking_id', 'in', source_pickings.ids)])
            cancelled_outbound_pickings = cancelled_log_model.search([('picking_id', 'in', linked_outbound_pickings.ids)]).mapped('picking_id').filtered(lambda picking: picking.state == 'cancel')
            if not cancelled_outbound_pickings:
                raise UserError('No blind clearance cancelled outgoing picking was found for this outbound order.')
            active_outbound_pickings = picking_model.search([('picking_type_code', '=', 'outgoing'), '|', '|', ('outbound_order_id', '=', order.id), ('origin', 'in', source_pickings.mapped('name')), ('move_ids.move_orig_ids.picking_id', 'in', source_pickings.ids)]).filtered(lambda picking: picking.state != 'cancel')
            if active_outbound_pickings:
                raise UserError('Blind clearance result sync is only allowed when every linked outgoing picking is cancelled: %s' % ', '.join(active_outbound_pickings.mapped('name')))
            outbound_pickings = cancelled_outbound_pickings.sorted('id')
            ws_op_order_no = ','.join(outbound_pickings.mapped('name'))
            success_log = order.get_hoymiles_success_log('Outbound Result', ws_op_order_no)
            if success_log:
                order.write({'set_outbound_result_sync': True, 'set_outbound_result_sync_time': success_log.request_time or fields.Datetime.now(), 'outbound_result_sync_error_msg': False})
                continue
            order.check_hoymiles_click_time('outbound_result_sync_click_time', 180105)
            groups = {}
            for line in order.outbound_order_product_ids:
                if not line.product_id:
                    continue
                barcode = line.product_id.barcode or line.product_id.default_code or ''
                group = groups.setdefault(barcode or '__UNKNOWN__', {'itemNum': barcode, 'shipQuantity': 0.0})
                group['shipQuantity'] += line.quantity or 0.0
            if not groups:
                raise UserError('The outbound order has no product lines to sync.')
            local_time = order.get_local_time('NL', order.actual_outbound_datetime)
            payload = {'thirdPartyWsCode': 'WD', 'thirdPartyWsName': 'WD warehouse', 'wsOpOrderNo': ws_op_order_no, 'reference': order.reference, 'operationTime': local_time.strftime('%Y-%m-%d %H:%M:%S'), 'attribute1': '', 'attribute2': '', 'attribute3': '', 'attribute4': '', 'attribute5': '', 'attribute6': '', 'attribute7': '', 'attribute8': '', 'attribute9': '', 'attribute10': '', 'lines': [{'itemNum': group['itemNum'], 'shipQuantity': int(group['shipQuantity'] or 0), 'shipTime': local_time.strftime('%Y-%m-%d %H:%M:%S')} for group in groups.values()], 'serials': []}
            token = self.env['hoymiles.token.utils'].get_oauth_token()
            api_url = api_url_model.search([('name', '=', 'outbound-result-sync')], limit=1)
            if not token:
                raise UserError('Failed to retrieve OAuth token.')
            if not api_url or not api_url.url:
                raise UserError('API URL configuration is missing.')
            try:
                response = requests.post(api_url.url, headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'}, data=json.dumps(payload), timeout=60)
                response_data = response.json()
                api_log_model.create({'request_source': 'Outbound Result', 'request_time': fields.Datetime.now(), 'request_path': api_url.url, 'request_data': json.dumps(payload), 'response_data': response.text})
                if response.status_code == 200 and response_data.get('failed') is False:
                    order.write({'set_outbound_result_sync': True, 'set_outbound_result_sync_time': order.actual_outbound_datetime, 'outbound_result_sync_error_msg': False})
                else:
                    order.write({'set_outbound_result_sync': False, 'set_outbound_result_sync_time': False, 'outbound_result_sync_error_msg': response.text})
            except (requests.exceptions.RequestException, ValueError) as error:
                api_log_model.create({'request_source': 'Outbound Result', 'request_time': fields.Datetime.now(), 'request_path': api_url.url, 'request_data': json.dumps(payload), 'response_data': False, 'exception_details': str(error)})
                order.write({'set_outbound_result_sync': False, 'set_outbound_result_sync_time': False, 'outbound_result_sync_error_msg': str(error)})
        return True

    def action_set_outbound_result_sync(self):
        if not self.env.context.get('blind_clearance_result_sync_processed'):
            special_orders = self.filtered(lambda order: order.blind_clearance_result_sync and order.project and (order.project.name or '').lower() == 'hoymiles')
            if special_orders:
                special_orders.action_set_blind_clearance_outbound_result_sync()
            normal_orders = self - special_orders
            if normal_orders:
                return normal_orders.with_context(blind_clearance_result_sync_processed=True).action_set_outbound_result_sync()
            return True
        for order in self:
            if order.project and (order.project.name or '').lower() == 'hoymiles':
                if order.set_outbound_result_sync:
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': 'Outbound Result 已回传成功，请勿重复回传。', 'type': 'warning', 'sticky': False}}

                picking_env = order.env['stock.picking'].sudo()
                outbound_list = order.get_hoymiles_outbound_sync_picking_list()
                if not outbound_list:
                    pick_list = picking_env.search([('outbound_order_id', '=', order.id), ('state', '=', 'done')])
                    outbound_list = picking_env.browse()
                    for pick in pick_list:
                        current_outbound_list = picking_env.search(
                            [('origin', '=', pick.name), ('picking_type_code', '=', 'outgoing'), ('state', '!=', 'cancel')])
                        if not current_outbound_list:
                            current_outbound_list = pick.move_ids.move_dest_ids.picking_id.filtered(
                                lambda picking: picking.picking_type_code == 'outgoing' and picking.state != 'cancel'
                            )
                        if not current_outbound_list:
                            current_outbound_list = picking_env.search([
                                ('picking_type_code', '=', 'outgoing'),
                                ('state', '!=', 'cancel'),
                                ('move_ids.move_orig_ids.picking_id', '=', pick.id),
                            ])
                        outbound_list |= current_outbound_list

                outbound_result_ws_op_order_no = ','.join(outbound_list.sorted('id').mapped('name'))
                success_log = order.get_hoymiles_success_log('Outbound Result', outbound_result_ws_op_order_no)

                if success_log:
                    order.write({'set_outbound_result_sync': True, 'set_outbound_result_sync_time': success_log.request_time or fields.Datetime.now(), 'outbound_result_sync_error_msg': False})
                    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': '提示', 'message': '已根据成功日志修正 Outbound Result 状态，请勿重复回传。', 'type': 'success', 'sticky': False,'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},}}

                if not order.actual_outbound_datetime:
                    raise UserError('请先填写实际出库时间，再回传出库结果。')

                order.check_hoymiles_outbound_result_quantity()

                order.check_hoymiles_click_time('outbound_result_sync_click_time', 180105)
        return super().action_set_outbound_result_sync()
