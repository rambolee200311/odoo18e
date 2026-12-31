# -*- coding: utf-8 -*-

import base64
import math
import os
import re
from io import BytesIO

from odoo import _, fields, models
from odoo.exceptions import UserError

try:
    import openpyxl
except ImportError:
    openpyxl = None


class HoymilesProductDataImport(models.Model):
    _name = "stock.barcode.lite.hoymiles.product.data.import"
    _description = "Hoymiles Product Data Import"
    _order = "id desc"

    name = fields.Char(string="Name", required=True, default="Hoymiles Product Data Import", copy=False, index=True)
    file = fields.Binary(string="Excel File", required=True, copy=False)
    filename = fields.Char(string="Filename", copy=False)
    state = fields.Selection([("draft", "Draft"), ("done", "Done"), ("partial", "Partial"), ("failed", "Failed")], string="State", default="draft", required=True, copy=False, index=True)
    total_count = fields.Integer(string="Total Count", copy=False)
    success_count = fields.Integer(string="Success Count", copy=False)
    failed_count = fields.Integer(string="Failed Count", copy=False)
    message = fields.Text(string="Import Message", copy=False)
    line_ids = fields.One2many("stock.barcode.lite.hoymiles.product.data.import.line", "import_id", string="Import Lines", copy=False)

    def action_import_data(self):
        for rec in self:
            if rec.line_ids:
                raise UserError(_("Import lines already exist. Retry failed lines from the import list."))
            workbook = None
            try:
                if not rec.file:
                    raise UserError(_("Please upload an Excel file."))
                if openpyxl is None:
                    raise UserError(_("openpyxl is required to import .xlsx files."))
                if os.path.splitext(rec.filename or "")[1].lower() != ".xlsx":
                    raise UserError(_("Only .xlsx files are supported."))
                workbook = openpyxl.load_workbook(BytesIO(base64.b64decode(rec.file)), read_only=True, data_only=True)
                rows = []
                field_aliases = {
                    "product_code": ("sku", "barcode", "productcode"),
                    "hs_code": ("hscode",),
                    "product_dimensions": ("cartondimension", "productdimensions", "dimensions"),
                    "description": ("description",),
                    "gross_weight": ("gw", "grossweight"),
                    "net_weight": ("nw", "netweight"),
                    "adr": ("adr", "dangerousgoods"),
                    "un_number": ("unnumber",),
                }
                field_columns = {"product_code": "product_code", "hs_code": "hs_code", "product_dimensions": "product_dimensions", "description": "description", "gross_weight": "gross_weight", "net_weight": "net_weight", "adr": "adr", "un_number": "un_number"}
                required_fields = tuple(field_aliases)
                for sheet in workbook.worksheets:
                    header_map = {}
                    header_row_number = 0
                    for row_number, row_values in enumerate(sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, 10), values_only=True), start=1):
                        normalized_headers = [re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower()) for value in row_values]
                        header_map = {}
                        for index, header in enumerate(normalized_headers):
                            for field_name, aliases in field_aliases.items():
                                if field_name not in header_map and any(header == alias or header.startswith(alias) for alias in aliases):
                                    header_map[field_name] = index
                        if all(field_name in header_map for field_name in required_fields):
                            header_row_number = row_number
                            break
                    if not header_row_number:
                        continue
                    for row_number, row_values in enumerate(sheet.iter_rows(min_row=header_row_number + 1, values_only=True), start=header_row_number + 1):
                        if not any(value is not None and str(value).strip() for value in row_values):
                            continue
                        row_data = {"sheet_name": sheet.title, "row_number": row_number}
                        for field_name, column_name in field_columns.items():
                            value = row_values[header_map[field_name]] if field_name in header_map and header_map[field_name] < len(row_values) else None
                            if isinstance(value, float) and value.is_integer():
                                value = int(value)
                            row_data[column_name] = "" if value is None else str(value).strip()
                        rows.append(row_data)
                if not rows:
                    raise UserError(_("The Excel file has no product data rows with the required headers."))
            except Exception as error:
                rec.write({"state": "failed", "message": str(error), "total_count": 0, "success_count": 0, "failed_count": 0})
                continue
            finally:
                if workbook:
                    workbook.close()

            line_model = rec.env["stock.barcode.lite.hoymiles.product.data.import.line"]
            for row_data in rows:
                line = line_model.create({"import_id": rec.id, **row_data})
                try:
                    with rec.env.cr.savepoint():
                        line.process_import_line()
                except Exception as error:
                    line.write({"state": "failed", "error_message": str(error)})
            rec.update_import_result()
        return {"type": "ir.actions.client", "tag": "reload"}

    def update_import_result(self):
        for rec in self:
            success_count = len(rec.line_ids.filtered(lambda line: line.state == "success"))
            failed_count = len(rec.line_ids.filtered(lambda line: line.state == "failed"))
            state = "done" if not failed_count else "partial" if success_count else "failed"
            rec.write({
                "total_count": len(rec.line_ids),
                "success_count": success_count,
                "failed_count": failed_count,
                "state": state,
                "message": _("Import finished. Success: %(success)s, failed: %(failed)s.") % {"success": success_count, "failed": failed_count},
            })

    def action_open_import_lines(self):
        for rec in self:
            action = rec.env.ref("stock_barcode_lite.action_hoymiles_product_data_import_line").sudo().read()[0]
            action["domain"] = [("import_id", "=", rec.id)]
            action["context"] = {"default_import_id": rec.id}
            return action
        return {"type": "ir.actions.act_window_close"}


class HoymilesProductDataImportLine(models.Model):
    _name = "stock.barcode.lite.hoymiles.product.data.import.line"
    _description = "Hoymiles Product Data Import Line"
    _order = "id desc"

    import_id = fields.Many2one("stock.barcode.lite.hoymiles.product.data.import", string="Import", required=True, ondelete="cascade", copy=False, index=True)
    sheet_name = fields.Char(string="Sheet Name", copy=False)
    row_number = fields.Integer(string="Row Number", copy=False, index=True)
    product_code = fields.Char(string="SKU / Barcode", copy=False, index=True)
    product_id = fields.Many2one("product.product", string="Product", copy=False, index=True)
    hs_code = fields.Char(string="HS Code", copy=False)
    product_dimensions = fields.Char(string="Carton Dimension", copy=False)
    description = fields.Text(string="Description", copy=False)
    gross_weight = fields.Char(string="Gross Weight (kg)", copy=False)
    net_weight = fields.Char(string="Net Weight (kg)", copy=False)
    adr = fields.Char(string="ADR", copy=False)
    un_number = fields.Char(string="UN Number", copy=False)
    state = fields.Selection([("success", "Success"), ("failed", "Failed")], string="State", default="failed", required=True, copy=False, index=True)
    error_message = fields.Text(string="Error", copy=False)

    def process_import_line(self):
        for rec in self:
            product_code = (rec.product_code or "").strip()
            if not product_code:
                raise UserError(_("Row %s: SKU / barcode is required.") % rec.row_number)
            products = rec.env["product.product"].sudo().with_context(active_test=False).search([("barcode", "=", product_code)], limit=2)
            if not products:
                raise UserError(_("Row %(row)s: barcode %(barcode)s was not found.") % {"row": rec.row_number, "barcode": product_code})
            if len(products) > 1:
                raise UserError(_("Row %(row)s: barcode %(barcode)s matches multiple products.") % {"row": rec.row_number, "barcode": product_code})

            product_values = {}
            weight_field_map = {"gross_weight": "gross_weight", "net_weight": "weight"}
            provided_weight_fields = set()
            for field_name, product_field_name in weight_field_map.items():
                raw_value = (getattr(rec, field_name) or "").strip()
                if raw_value == "/":
                    raw_value = ""
                if raw_value:
                    provided_weight_fields.add(field_name)
                if not raw_value:
                    weight = 0.0
                else:
                    try:
                        weight = float(raw_value.replace(",", ""))
                    except ValueError as error:
                        raise UserError(_("Row %(row)s: %(field)s must be a number.") % {"row": rec.row_number, "field": field_name.replace("_", " ")}) from error
                if not math.isfinite(weight) or weight < 0:
                    raise UserError(_("Row %(row)s: %(field)s must be a non-negative number.") % {"row": rec.row_number, "field": field_name.replace("_", " ")})
                product_values[product_field_name] = weight
            if len(provided_weight_fields) == len(weight_field_map) and product_values["gross_weight"] < product_values["weight"]:
                raise UserError(_("Row %s: Gross Weight must be greater than or equal to Net Weight.") % rec.row_number)
            if rec.hs_code:
                product_values["hs_code"] = rec.hs_code.strip()
            if rec.description:
                product_values["product_description"] = rec.description.strip()
            if rec.un_number:
                product_values["un_code"] = rec.un_number.strip()
            if rec.product_dimensions:
                product_values["product_dimensions"] = rec.product_dimensions.strip()
            if rec.adr:
                adr_value = re.sub(r"[\s_-]+", "", rec.adr.casefold())
                negative_values = {"0", "false", "no", "n", "否", "非危险", "非危险品", "normal", "普通", "noadr", "n/a", "na", "不适用", "无"}
                positive_values = {"1", "true", "yes", "y", "是", "危险", "危险品", "dangerous", "adr", "x", "√", "✓", "有"}
                if adr_value in negative_values:
                    is_dg = False
                elif adr_value in positive_values or any(value in adr_value for value in ("危险", "dangerous", "adr", "dg")):
                    is_dg = True
                else:
                    raise UserError(_("Row %(row)s: ADR value '%(value)s' is not a recognized dangerous-goods marker.") % {"row": rec.row_number, "value": rec.adr})
                if is_dg and not (rec.un_number or "").strip():
                    raise UserError(_("Row %(row)s: UN Number is required when ADR is Yes.") % {"row": rec.row_number})
                product_values["is_dg"] = is_dg

            product = rec.env["product.product"].browse(products[0].id)
            if product_values:
                product.write(product_values)
            rec.write({"product_id": product.id, "state": "success", "error_message": False})

    def action_retry_import(self):
        import_records = self.mapped("import_id")
        for rec in self:
            if rec.state != "failed":
                continue
            try:
                with rec.env.cr.savepoint():
                    rec.process_import_line()
            except Exception as error:
                rec.write({"state": "failed", "error_message": str(error)})
        import_records.update_import_result()
        return {"type": "ir.actions.client", "tag": "reload"}
