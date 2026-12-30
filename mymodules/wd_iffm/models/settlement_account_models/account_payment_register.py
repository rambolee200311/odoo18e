# -*- coding: utf-8 -*-

from odoo import models


class AccountPaymentRegister(models.TransientModel):
    _inherit = "account.payment.register"

    def action_create_payments(self):
        result = super().action_create_payments()
        for rec in self:
            operation_vendor_bills = rec.line_ids.move_id.filtered(lambda move: move.move_type == "in_invoice" and (move.handover_id or move.clearance_id))
            operation_vendor_bills.action_confirm_paid_sync_operation()
        return result


class AccountPayment(models.Model):
    _inherit = "account.payment"

    def action_draft(self):
        bills = self.env["account.move"]
        for rec in self:
            bills |= rec.move_id._get_reconciled_invoices().filtered(lambda move: move.move_type == "in_invoice" and (move.handover_id or move.clearance_id))
        result = super().action_draft()
        bills.action_reset_operation_payment_sync()
        return result

    def action_cancel(self):
        bills = self.env["account.move"]
        for rec in self:
            bills |= rec.move_id._get_reconciled_invoices().filtered(lambda move: move.move_type == "in_invoice" and (move.handover_id or move.clearance_id))
        result = super().action_cancel()
        bills.action_reset_operation_payment_sync()
        return result

    def unlink(self):
        bills = self.env["account.move"]
        for rec in self:
            bills |= rec.move_id._get_reconciled_invoices().filtered(lambda move: move.move_type == "in_invoice" and (move.handover_id or move.clearance_id))
        result = super().unlink()
        bills.action_reset_operation_payment_sync()
        return result
