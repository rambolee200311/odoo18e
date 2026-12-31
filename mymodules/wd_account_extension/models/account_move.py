# -*- coding: utf-8 -*-

import base64
import io
import re

from odoo import _, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.misc import xlsxwriter


class AccountMove(models.Model):
    _inherit = "account.move"

    bank_proof_attachment_ids = fields.Many2many("ir.attachment", "account_move_bank_proof_attachment_rel", "move_id", "attachment_id", string="Bank Proof Attachments", copy=False, tracking=True)
    payment_info_synced = fields.Boolean(string="Payment Information Synced", readonly=True, copy=False, tracking=True)
    invoice_request_user_id = fields.Many2one("res.users", string="Invoice Applicant", readonly=True, index=True, copy=False, tracking=True)
    waybill_bill_number = fields.Char(string="Bill of Lading", readonly=True, index=True, copy=False)
    project_id = fields.Many2one("project.project", string="Project", readonly=True, ondelete="restrict", index=True, copy=False)
    invoice_no = fields.Char(string="Invoice No", readonly=True, index=True, copy=False)
    eta = fields.Date(string="ETA", readonly=True, index=True, copy=False)
    remark = fields.Text(string="Remark", copy=False)

    def check_invoice_applicant_permission(self):
        if not self.env.user.has_group("wd_account_extension.group_invoice_applicant"):
            raise AccessError(_("Only invoice applicants can submit invoice requests."))

    def action_force_register_payment(self):
        vendor_bills = self.filtered(lambda move: move.move_type == "in_invoice")
        if len(vendor_bills.mapped("partner_id")) > 1:
            raise ValidationError(_("Only vendor bills from the same vendor can be paid together."))
        return super().action_force_register_payment()

    def action_post_invoice_request(self):
        self.check_invoice_applicant_permission()
        for rec in self:
            if rec.move_type != "in_invoice" or rec.invoice_request_user_id != self.env.user:
                raise AccessError(_("You can only post your own vendor bill request."))
        return self.sudo().action_post()

    def action_cancel_invoice_request(self):
        self.check_invoice_applicant_permission()
        for rec in self:
            if rec.move_type != "in_invoice" or rec.invoice_request_user_id != self.env.user:
                raise AccessError(_("You can only revoke your own vendor bill request."))
            move = rec.sudo()
            if move.state == "posted":
                move.button_draft()
            if move.state == "draft":
                move.button_cancel()
        return True


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    charge_item_id = fields.Many2one("world.depot.charge.item", string="Charge Item", ondelete="restrict", copy=False, index=True)
    remark = fields.Text(string="Remark", copy=False)
    waybill_bill_number = fields.Char(related="move_id.waybill_bill_number", string="Bill of Lading", store=True, readonly=True, index=True)
    project_id = fields.Many2one(related="move_id.project_id", string="Project", store=True, readonly=True, index=True)
    invoice_no = fields.Char(related="move_id.invoice_no", string="Invoice No", store=True, readonly=True, index=True)
    eta = fields.Date(related="move_id.eta", string="ETA", store=True, readonly=True, index=True)
    move_status_in_payment = fields.Selection(related="move_id.status_in_payment", string="Status", store=True, readonly=True)
    move_invoice_date_due = fields.Date(related="move_id.invoice_date_due", string="Invoice Due Date", store=True, readonly=True)

    def action_export_vendor_bill_line_xlsx(self):
        if not self:
            raise ValidationError(_("Please select vendor bill lines to export."))
        partner_ids = self.mapped("partner_id")
        project_ids = self.mapped("project_id")
        if len(partner_ids) != 1 or self.filtered(lambda rec: not rec.partner_id):
            raise ValidationError(_("Only vendor bill lines for the same payee can be exported together."))
        if len(project_ids) != 1 or self.filtered(lambda rec: not rec.project_id):
            raise ValidationError(_("Only vendor bill lines for the same project can be exported together."))
        if not xlsxwriter:
            raise ValidationError(_("xlsxwriter is not installed."))
        first_rec = self[:1]
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        worksheet = workbook.add_worksheet("Vendor Bill Lines")
        header_format = workbook.add_format({"bold": True, "bg_color": "#D9EAF7", "border": 1, "align": "center", "valign": "vcenter"})
        cell_format = workbook.add_format({"border": 1})
        amount_format = workbook.add_format({"border": 1, "num_format": "€#,##0.00"})
        headers = ["Invoice Date", "Payee", "Bill of Lading", "Project（项目）", "Item Name(费用项目名称)", "Invoice No", "ETA", "Due Date", "Amount（欧元金额）", "Pay Date"]
        worksheet.set_column(0, 0, 14)
        worksheet.set_column(1, 1, 24)
        worksheet.set_column(2, 2, 22)
        worksheet.set_column(3, 3, 24)
        worksheet.set_column(4, 4, 28)
        worksheet.set_column(5, 5, 20)
        worksheet.set_column(6, 9, 14)
        worksheet.write_row(0, 0, headers, header_format)
        for row, rec in enumerate(self, start=1):
            invoice_partials = rec.move_id._get_reconciled_invoices_partials()[0]
            payment_dates = [counterpart_line.payment_id.date for _, _, counterpart_line in invoice_partials if counterpart_line.payment_id and counterpart_line.payment_id.date]
            values = [fields.Date.to_string(rec.invoice_date) or "", rec.partner_id.display_name or "", rec.waybill_bill_number or "", rec.project_id.display_name or "", rec.charge_item_id.item_name or rec.charge_item_id.display_name or "", rec.invoice_no or "", fields.Date.to_string(rec.eta) or "", fields.Date.to_string(rec.move_id.invoice_date_due) or "", rec.price_subtotal, fields.Date.to_string(max(payment_dates)) if payment_dates else ""]
            worksheet.write_row(row, 0, values[:8], cell_format)
            worksheet.write_number(row, 8, values[8] or 0.0, amount_format)
            worksheet.write(row, 9, values[9], cell_format)
        workbook.close()
        filename_parts = [first_rec.invoice_date.strftime("%Y%m%d") if first_rec.invoice_date else "No_Date", first_rec.partner_id.display_name or "No_Payee", first_rec.project_id.display_name or "No_Project"]
        filename = "%s.xlsx" % "_".join(re.sub(r'[\\/:*?"<>|]', "-", value) for value in filename_parts)
        attachment = self.env["ir.attachment"].create({"name": filename, "type": "binary", "datas": base64.b64encode(output.getvalue()), "res_model": first_rec._name, "res_id": first_rec.id, "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})
        return {"type": "ir.actions.act_url", "url": "/web/content/%s?download=true" % attachment.id, "target": "self"}

    def get_formview_action(self, access_uid=None):
        for rec in self:
            if self.env.context.get("open_vendor_bill") and rec.move_id:
                return rec.move_id.get_formview_action(access_uid=access_uid)
        return super().get_formview_action(access_uid=access_uid)
