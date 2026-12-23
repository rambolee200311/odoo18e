import io
import uuid
import zipfile
from datetime import date, datetime

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install", "local_dataset_xlsx")
class TestLocalDatasetXlsx(TransactionCase):
    def test_export_dataset_xlsx_is_local_and_attached_without_returning_rows(self):
        admin = self.env.ref("base.user_admin")
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )
        run_key = "xlsx-test-" + uuid.uuid4().hex
        columns = [
            {"key": "product", "label": "Product", "type": "char", "slot": "char_01", "visible": True, "sortable": True, "searchable": True},
            {"key": "quantity", "label": "Quantity", "type": "float", "slot": "float_02", "visible": True, "sortable": True, "searchable": True},
            {"key": "inventory_date", "label": "Inventory Date", "type": "date", "slot": "date_03", "visible": True, "sortable": True, "searchable": True},
            {"key": "recorded_at", "label": "Recorded At", "type": "datetime", "slot": "datetime_04", "visible": True, "sortable": True, "searchable": True},
        ]
        result_sets = self.env["wd.agent.result.set"].with_user(admin)
        header = result_sets._create_internal(run_key=run_key, schema_json={"columns": columns})
        result_sets._create_rows_internal(header.result_ref, [
            {"char_01": "XLSX-DETAIL-A", "float_02": 3.5, "date_03": date(2026, 12, 1), "datetime_04": datetime(2026, 12, 1, 8, 30)},
            {"char_01": "XLSX-DETAIL-B", "float_02": 4.0, "date_03": date(2026, 12, 2), "datetime_04": datetime(2026, 12, 2, 9, 45)},
        ], run_key=run_key)
        summary = result_sets._create_internal(run_key=run_key, schema_json={"columns": columns})
        result_sets._create_rows_internal(summary.result_ref, [
            {"char_01": "Total", "float_02": 7.5, "date_03": date(2026, 12, 2), "datetime_04": datetime(2026, 12, 2, 9, 45)},
        ], run_key=run_key)

        attachments = []
        output = self.env["wd.agent.runtime"].with_user(admin)._execute_tool(
            "export_dataset_xlsx",
            {
                "file_name": "local-stock-report.xlsx",
                "sheets": [
                    {"name": "Detail", "result_ref": header.result_ref},
                    {"name": "Summary", "result_ref": summary.result_ref},
                ],
            },
            [], [], None, {}, run_key,
            collected_attachments=attachments,
        )
        self.assertEqual(output["delivery"], "local_attachment")
        self.assertEqual(output["total_rows"], 3)
        self.assertEqual([sheet["row_count"] for sheet in output["sheets"]], [2, 1])
        self.assertNotIn("XLSX-DETAIL-A", str(output))
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0]["mimetype"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        with zipfile.ZipFile(io.BytesIO(attachments[0]["content"])) as workbook:
            self.assertIsNone(workbook.testzip())
            self.assertIn("xl/worksheets/sheet1.xml", workbook.namelist())
            self.assertIn("xl/worksheets/sheet2.xml", workbook.namelist())
            detail_xml = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("XLSX-DETAIL-A", detail_xml)
            self.assertIn("XLSX-DETAIL-B", detail_xml)
            self.assertIn('r="C2"', detail_xml)
            self.assertIn('r="D2"', detail_xml)
