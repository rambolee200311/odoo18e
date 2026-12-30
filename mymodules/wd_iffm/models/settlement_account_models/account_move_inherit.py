#     'description': """
# 期间对账单、发票生成、会计扩展字段
#     """,

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError
import logging
_logger = logging.getLogger(__name__)

class AccountMoveInherit(models.Model):
    _inherit = "account.move"

    handover_id = fields.Many2one("operation.order.handover", string="Handover", ondelete="set null", copy=False, index=True)
    clearance_id = fields.Many2one("operation.order.clearance", string="Clearance", ondelete="set null", copy=False, index=True)
    clearance_invoice_reference = fields.Char(string="Clearance Invoice Reference", readonly=True, copy=False, index=True)
    def action_push_customer_invoice_files_to_period(self):
        for rec in self:
            if rec.move_type != "out_invoice":
                raise ValidationError(_("Only customer invoices can push files to statement period."))

            statement_period_id = self.env["statement.period"].search([
                ("customer_invoice_id", "=", rec.id),

            ], limit=1)
            if not statement_period_id:
                raise ValidationError(_("No statement period found for this invoice."))
            attachments = self.env["ir.attachment"].sudo().search([
                ("res_model", "=", "account.move"),
                ("res_id", "=", rec.id),
            ])
            if not attachments:
                raise ValidationError(_("No attachments found on this invoice."))

            period = statement_period_id
            add_ids = [att_id for att_id in attachments.ids]
            period.write({"customer_invoice_attachment_ids": [(4, att_id) for att_id in add_ids]})

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Success"),
                "message": _("Invoice files have been pushed to statement period."),
                "type": "success",
                "sticky": False,
            },
        }

    def action_confirm_paid_sync_operation(self):
        for move in self:
            if move.move_type != "in_invoice":
                raise ValidationError(_("Only vendor bills can be confirmed."))
            if move.payment_info_synced:
                raise ValidationError(_("Payment information has already been synced."))
            if move.state != "posted":
                raise ValidationError(_("Vendor bill must be posted first."))
            if move.payment_state != "paid":
                raise ValidationError(_("Vendor bill is not fully paid."))
            if not move.bank_proof_attachment_ids:
                raise ValidationError(_("Bank proof (water slip) is required."))

            handover_line_env = self.env["operation.order.handover.invoice.line"]
            clearance_line_env = self.env["operation.order.clearance.invoice.line"]

            handover_lines = handover_line_env.browse(handover_line_env.sudo().search([("vendor_invoice_id", "=", move.id)]).ids)
            clearance_lines = clearance_line_env.browse(clearance_line_env.sudo().search([("vendor_invoice_id", "=", move.id)]).ids)

            if not handover_lines and not clearance_lines:
                raise ValidationError(_("No related handover/clearance invoice line found."))

            payment_dates = move._get_reconciled_payments().mapped("date")
            paid_time = fields.Datetime.to_datetime(max(payment_dates)) if payment_dates else fields.Datetime.now()
            for line in handover_lines:
                line.write({"payment_state": "paid", "paid_user_id": self.env.user.id, "paid_time": paid_time})
                new_attach_ids = []
                for att in move.bank_proof_attachment_ids:
                    new_att = att.copy({"res_model": "operation.order.handover.invoice.line", "res_id": line.id})
                    new_attach_ids.append(new_att.id)
                if new_attach_ids:
                    line.write({"bank_proof_attachment_ids": [(4, att_id) for att_id in new_attach_ids]})

            for line in clearance_lines:
                line.write({"payment_state": "paid", "paid_user_id": self.env.user.id, "paid_time": paid_time})
                new_attach_ids = []
                for att in move.bank_proof_attachment_ids:
                    new_att = att.copy({"res_model": "operation.order.clearance.invoice.line", "res_id": line.id})
                    new_attach_ids.append(new_att.id)
                if new_attach_ids:
                    line.write({"bank_proof_attachment_ids": [(4, att_id) for att_id in new_attach_ids]})

            handover_lines.mapped("handover_id").action_recompute_state()
            clearance_lines.mapped("clearance_id").action_recompute_state()
            move.write({"payment_info_synced": True})
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": _("Payment Paid"), "message": _("Payment sync completed."), "type": "success", "sticky": False,
                       "next": {"type": "ir.actions.client", "tag": "soft_reload"}},
        }

    def action_confirm_paid_sync_handover(self):
        for move in self:
            if move.move_type != "in_invoice":
                raise ValidationError(_("Only vendor bills can be confirmed."))
            if move.payment_info_synced:
                raise ValidationError(_("Payment information has already been synced."))
            if move.state != "posted":
                raise ValidationError(_("Vendor bill must be posted first."))
            if move.payment_state != "paid":
                raise ValidationError(_("Vendor bill is not fully paid."))
            if not move.bank_proof_attachment_ids:
                raise ValidationError(_("Bank proof (water slip) is required."))

            invoice_line_model = self.env["operation.order.handover.invoice.line"]
            invoice_line = invoice_line_model.browse(invoice_line_model.sudo().search([
                ("vendor_invoice_id", "=", move.id),
            ], limit=1).ids)
            if not invoice_line:
                raise ValidationError(_("No related handover invoice line found."))
            _logger.info(
                "[Handover Sync] Found handover invoice line %s for bill %s",
                invoice_line.id, move.id
            )
            payment_dates = move._get_reconciled_payments().mapped("date")
            paid_time = fields.Datetime.to_datetime(max(payment_dates)) if payment_dates else fields.Datetime.now()

            invoice_line.write({
                "payment_state": "paid",
                "paid_user_id": self.env.user.id,
                "paid_time": paid_time,
            })

            new_attach_ids = []
            for att in move.bank_proof_attachment_ids:
                new_att = att.copy({
                    "res_model": "operation.order.handover.invoice.line",
                    "res_id": invoice_line.id,
                })
                new_attach_ids.append(new_att.id)

            if new_attach_ids:
                invoice_line.write({
                    "bank_proof_attachment_ids": [(4, i) for i in new_attach_ids]
                })
                _logger.info(
                    "[Handover Sync] Linked %s bank proof attachments to handover invoice line %s",
                    len(new_attach_ids), invoice_line.id
                )

            invoice_line.mapped("handover_id").action_recompute_state()
            move.write({"payment_info_synced": True})
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Payment Paid"),
                "message": _("Payment Paid has been submitted successfully."),
                "type": "success",
                "sticky": False,
            },
        }

    def action_reset_operation_payment_sync(self):
        for move in self:
            if move.move_type != "in_invoice" or move.payment_state == "paid" or not move.payment_info_synced:
                continue
            handover_lines = move.handover_id.invoice_line_ids.filtered(lambda line: line.vendor_invoice_id == move)
            clearance_lines = move.clearance_id.invoice_line_ids.filtered(lambda line: line.vendor_invoice_id == move)
            for line in handover_lines:
                line_attachments = line.bank_proof_attachment_ids
                line.write({"payment_state": "paying", "paid_user_id": False, "paid_time": False, "bank_proof_attachment_ids": [(5, 0, 0)]})
                line_attachments.unlink()
            for line in clearance_lines:
                line_attachments = line.bank_proof_attachment_ids
                line.write({"payment_state": "paying", "paid_user_id": False, "paid_time": False, "bank_proof_attachment_ids": [(5, 0, 0)]})
                line_attachments.unlink()
            move.write({"payment_info_synced": False})
            handover_lines.mapped("handover_id").action_recompute_state()
            clearance_lines.mapped("clearance_id").action_recompute_state()
        return True
