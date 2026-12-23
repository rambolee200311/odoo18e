import uuid
from lxml import etree
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models.agent_runtime import SafeToolExecutionError, _INSTRUCTIONS


@tagged("post_install", "-at_install", "url_transform")
class TestWdAgentResultStringAndUrl(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.runtime = cls.env["wd.agent.runtime"]
        cls.result_sets = cls.env["wd.agent.result.set"]
        cls.rows = cls.env["wd.agent.result.row"]

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )

    def _dataset(self, run_key=None, value="Current result"):
        run_key = run_key or uuid.uuid4().hex
        header = self.result_sets._create_internal(
            run_key=run_key,
            schema_json={"columns": [{
                "key": "label", "label": "Label", "type": "char", "slot": "char_01",
                "visible": True, "sortable": True, "searchable": True,
            }]},
        )
        self.result_sets._create_rows_internal(
            header.result_ref, [{"char_01": value}], run_key=run_key,
        )
        return header, run_key

    def _transform(self, header, run_key, calculation):
        return self.runtime._transform_result({
            "result_ref": header.result_ref,
            "calculations": [calculation],
        }, run_key=run_key)

    def _calculation(self, key, column_type, expression):
        return {
            "key": key,
            "label": key,
            "type": column_type,
            "expression": expression,
        }

    def _publish_navigation_mapping(self, body):
        """用事务内的现有 Catalog 记录验证唯一中央 Action Mapping。"""
        Document = self.env["wd.agent.knowledge.document"]
        mapping = Document.search([("code", "=", "mapping.navigation_actions")], limit=1)
        if not mapping:
            mapping = Document.create({
                "code": "mapping.navigation_actions",
                "name": "Navigation Actions Mapping",
                "kind": "mapping", "visibility": "public", "active": True,
                # 导航条目中的 model 是唯一模型范围来源，不硬编码 model_hints 列表。
                "model_hints": "",
            })
        version = self.env["wd.agent.knowledge.version"].create({
            "document_id": mapping.id,
            "version_no": mapping._next_version_number(),
            "state": "draft",
            "markdown_body": body,
            "change_summary": "Test centralized navigation metadata",
        })
        version.action_publish()
        return mapping

    def test_format_accepts_literal_ids_without_materialized_id_columns(self):
        header, run_key = self._dataset()
        before_actions = self.env["ir.actions.act_window"].sudo().search_count([])
        result = self._transform(header, run_key, self._calculation(
            "record_url", "url", {
                "op": "format",
                "template": "/odoo/action-{action_id}/{record_id}",
                "values": {
                    "action_id": {"literal": 123},
                    "record_id": {"literal": 456},
                },
            },
        ))

        derived = self.result_sets._get_header_internal(result["result_ref"], run_key=run_key)
        row = self.rows.search([("result_set_id", "=", derived.id)], limit=1)
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["schema"][1]["type"], "url")
        self.assertEqual(derived.schema_json["columns"][1]["slot"], "char_02")
        self.assertEqual(row.char_02, "/odoo/action-123/456")
        self.assertNotIn("action_id", {column["key"] for column in derived.schema_json["columns"]})
        self.assertNotIn("record_id", {column["key"] for column in derived.schema_json["columns"]})
        self.assertEqual(self.env["ir.actions.act_window"].sudo().search_count([]), before_actions)

    def test_concat_supports_scalar_literals_and_prior_columns(self):
        header, run_key = self._dataset(value="SKU")
        result = self._transform(header, run_key, self._calculation(
            "label_text", "char", {
                "op": "concat",
                "parts": [
                    {"literal": "Product "},
                    {"column": "label"},
                    {"literal": " #"},
                    {"literal": 42},
                    {"literal": False},
                ],
            },
        ))
        derived = self.result_sets._get_header_internal(result["result_ref"], run_key=run_key)
        row = self.rows.search([("result_set_id", "=", derived.id)], limit=1)
        self.assertEqual(row.char_02, "Product SKU #42false")

    def test_format_supports_prior_dataset_column_reference(self):
        header, run_key = self._dataset(value="SKU-001")
        result = self._transform(header, run_key, self._calculation(
            "product_path", "url", {
                "op": "format",
                "template": "/products/{code}",
                "values": {"code": {"column": "label"}},
            },
        ))
        derived = self.result_sets._get_header_internal(result["result_ref"], run_key=run_key)
        row = self.rows.search([("result_set_id", "=", derived.id)], limit=1)
        self.assertEqual(row.char_02, "/products/SKU-001")

    def test_url_view_uses_widget_only_for_url_logical_column(self):
        header, run_key = self._dataset()
        result = self._transform(header, run_key, self._calculation(
            "record_url", "url", {
                "op": "format", "template": "/odoo/action-{action}/{record}",
                "values": {"action": {"literal": 123}, "record": {"literal": 456}},
            },
        ))
        view = self.env["wd.agent.view.generator"].create_result_view(
            name="URL Dataset test", view_type="list", result_ref=result["result_ref"],
            run_key=run_key,
        )
        list_view = self.env["ir.ui.view"].sudo().browse(view["view_id"])
        arch = etree.fromstring(list_view.arch_db.encode())
        fields = {node.get("name"): node for node in arch.xpath("//field")}
        self.assertEqual(fields["char_02"].get("widget"), "url")
        self.assertIsNone(fields["char_01"].get("widget"))

    def test_worker_output_schema_reuses_char_storage_and_url_validator(self):
        executor = self.env["wd.agent.local.script.executor"]
        columns = executor._normalize_output_columns([{
            "key": "link", "label": "Link", "type": "url",
        }])
        self.assertEqual(columns[0]["slot"], "char_01")
        self.assertEqual(columns[0]["type"], "url")
        self.assertEqual(
            self.runtime._coerce_result_value(
                "/odoo/action-123/456", "url", columns[0], enforce_text_limit=True,
            ),
            "/odoo/action-123/456",
        )
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.runtime._coerce_result_value(
                "javascript:alert(1)", "url", columns[0], enforce_text_limit=True,
            )
        self.assertEqual(caught.exception.error_type, "unsafe_url")

    def test_url_allowlist_and_length_limits(self):
        header, run_key = self._dataset()
        for valid in (
            "https://example.test/path",
            "http://example.test/path",
            "/odoo/action-123/456",
        ):
            with self.subTest(valid=valid):
                result = self._transform(header, run_key, self._calculation(
                    "link", "url", {"op": "concat", "parts": [{"literal": valid}]},
                ))
                derived = self.result_sets._get_header_internal(result["result_ref"], run_key=run_key)
                row = self.rows.search([("result_set_id", "=", derived.id)], limit=1)
                self.assertEqual(row.char_02, valid)

        before = self.env["wd.agent.result.set"].sudo().search_count([])
        for unsafe in (
            "javascript:alert(1)", "data:text/html,unsafe", "file:///tmp/a",
            "ftp://example.test/a", "//example.test/path", "///example.test/path",
            "/odoo/unsafe\\path", "https://user:pass@example.test/a",
            "https:///missing-host", " https://example.test/a",
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(SafeToolExecutionError) as caught:
                    self._transform(header, run_key, self._calculation(
                        "link", "url", {"op": "concat", "parts": [{"literal": unsafe}]},
                    ))
                self.assertEqual(caught.exception.error_type, "unsafe_url")
        self.assertEqual(
            self.env["wd.agent.result.set"].sudo().search_count([]), before,
            "failed URL validation must roll back partial derived headers",
        )

        with self.assertRaises(SafeToolExecutionError) as caught:
            self._transform(header, run_key, self._calculation(
                "link", "url", {"op": "concat", "parts": [{"literal": "https://e.test/" + "a" * 2048}]},
            ))
        self.assertEqual(caught.exception.error_type, "url_result_too_long")

    def test_calculated_char_limit_and_expression_allowlist(self):
        header, run_key = self._dataset()
        with self.assertRaises(SafeToolExecutionError) as caught:
            self._transform(header, run_key, self._calculation(
                "long_text", "char", {"op": "concat", "parts": [{"literal": "x" * 4097}]},
            ))
        self.assertEqual(caught.exception.error_type, "string_result_too_long")

        invalid_expressions = (
            {"op": "concat", "parts": [{"literal": {"nested": "value"}}]},
            {"op": "concat", "parts": [{"column": "missing"}]},
            {"op": "format", "template": "{label.__class__}", "values": {"label": {"column": "label"}}},
            {"op": "format", "template": "{label", "values": {"label": {"column": "label"}}},
            {"op": "format", "template": "{label:>10}", "values": {"label": {"column": "label"}}},
            {"op": "python", "code": "__import__('os').system('true')"},
        )
        for expression in invalid_expressions:
            with self.subTest(expression=expression):
                with self.assertRaises(SafeToolExecutionError):
                    self._transform(header, run_key, self._calculation("bad", "char", expression))

    def test_transform_function_schema_exposes_only_bounded_string_operations(self):
        definitions = {item["name"]: item for item in self.runtime._tool_definitions(include_ci=False)}
        transform = definitions["transform_result"]["parameters"]["properties"]["calculations"]["items"]
        self.assertEqual(transform["properties"]["type"]["enum"], ["integer", "float", "char", "url"])
        self.assertIn("concat", transform["properties"]["expression"]["properties"]["op"]["enum"])
        self.assertIn("format", transform["properties"]["expression"]["properties"]["op"]["enum"])
        self.assertNotIn("execute_python", definitions)

    def test_describe_model_returns_only_mapped_existing_actions_by_scenario(self):
        action_model = self.env["ir.actions.act_window"].sudo()
        action_a = action_model.create({
            "name": "Mapped Partner Action A", "res_model": "res.partner", "view_mode": "list,form",
        })
        action_b = action_model.create({
            "name": "Mapped Partner Action B", "res_model": "res.partner", "view_mode": "list,form",
        })
        wrong_model_action = action_model.create({
            "name": "Wrong Model Action", "res_model": "product.template", "view_mode": "list,form",
        })
        valid_other_model_action = action_model.create({
            "name": "Mapped Product Action", "res_model": "product.template", "view_mode": "list,form",
        })
        xmlid_model = self.env["ir.model.data"].sudo()
        xmlid_a = f"wd_agent_test.{uuid.uuid4().hex}"
        xmlid_b = f"wd_agent_test.{uuid.uuid4().hex}"
        xmlid_wrong = f"wd_agent_test.{uuid.uuid4().hex}"
        xmlid_product = f"wd_agent_test.{uuid.uuid4().hex}"
        for xmlid, action in (
            (xmlid_a, action_a), (xmlid_b, action_b),
            (xmlid_wrong, wrong_model_action), (xmlid_product, valid_other_model_action),
        ):
            module, name = xmlid.split(".", 1)
            xmlid_model.create({
                "module": module, "name": name, "model": "ir.actions.act_window",
                "res_id": action.id, "noupdate": True,
            })

        body = """```wd_agent_actions
[
  {"model": "res.partner", "scenario": "Customer workspace", "action_xmlid": "%s"},
  {"model": "res.partner", "scenario": "Supplier workspace", "action_xmlid": "%s"},
  {"model": "res.partner", "scenario": "Invalid cross-model mapping", "action_xmlid": "%s"},
  {"model": "product.template", "scenario": "Additional model added by Mapping", "action_xmlid": "%s"}
]
```""" % (xmlid_a, xmlid_b, xmlid_wrong, xmlid_product)
        mapping = self._publish_navigation_mapping(body)

        described = self.runtime._describe_model("res.partner", [])
        entries = [item for item in described["navigation_actions"] if item["mapping_code"] == mapping.code]
        self.assertEqual({item["scenario"] for item in entries}, {"Customer workspace", "Supplier workspace"})
        self.assertEqual({item["action_id"] for item in entries}, {action_a.id, action_b.id})
        self.assertTrue(all(item["model"] == "res.partner" for item in entries))
        self.assertTrue(all("domain" not in item and "context" not in item for item in entries))

        # 不增加 Python 模型白名单，也不需要为新模型创建 Skill 或关联 Mapping。
        product_entries = self.runtime._mapping_navigation_actions("product.template")
        self.assertEqual(len(product_entries), 1)
        self.assertEqual(product_entries[0]["mapping_code"], "mapping.navigation_actions")
        self.assertEqual(product_entries[0]["action_id"], valid_other_model_action.id)

        # 为新增模型显式配置既有 Object Access，验证完整 describe_model 入口仍先执行用户授权。
        product_model = self.env["ir.model"]._get("product.template")
        product_access = self.env["wd.agent.access"].sudo().search(
            [("model_id", "=", product_model.id)], limit=1,
        )
        if not product_access:
            product_access = self.env["wd.agent.access"].sudo().create({"model_id": product_model.id})
        product_access.write({"active": True, "perm_read": True})
        described_product = self.runtime._describe_model("product.template", [])
        self.assertEqual(
            [item["action_id"] for item in described_product["navigation_actions"]
             if item["mapping_code"] == mapping.code],
            [valid_other_model_action.id],
        )

        # 模式/选择仅控制知识正文，不改变 describe_model 的 Action 元数据。
        mode_results = [
            self.runtime.with_context(
                knowledge_mode=mode, knowledge_selection_ids=[],
            )._describe_model("res.partner", [])["navigation_actions"]
            for mode in ("auto", "manual", "auto_plus_manual", "all")
        ]
        self.assertTrue(all(result == mode_results[0] for result in mode_results[1:]))
        functions = {item.get("name") for item in self.runtime._tool_definitions(include_ci=False)}
        self.assertNotIn("read_actions", functions)
        self.assertNotIn("discover_actions", functions)

    def test_record_url_instruction_requires_describe_model_navigation_lookup(self):
        definitions = {item["name"]: item for item in self.runtime._tool_definitions(include_ci=False)}
        self.assertIn("navigation Actions", definitions["describe_model"]["description"])
        self.assertIn("requires calling describe_model for each target business model", _INSTRUCTIONS)
        self.assertIn(
            "even if a supplied Skill or Mapping already identifies the model and fields",
            _INSTRUCTIONS,
        )

    def test_legacy_business_mapping_action_blocks_are_not_runtime_sources(self):
        action = self.env.ref("stock.action_picking_tree_all")
        self._publish_navigation_mapping("""```wd_agent_actions
[]
```""")
        legacy_mapping = self.env["wd.agent.knowledge.document"].create({
            "code": f"mapping.legacy_action_{uuid.uuid4().hex}",
            "name": "Legacy Business Mapping",
            "kind": "mapping", "visibility": "public", "active": True,
            "model_hints": "stock.picking",
        })
        legacy_version = self.env["wd.agent.knowledge.version"].create({
            "document_id": legacy_mapping.id, "version_no": 1, "state": "draft",
            "markdown_body": """```wd_agent_actions
[
  {"model": "stock.picking", "scenario": "legacy", "action_xmlid": "stock.action_picking_tree_all"}
]
```""",
            "change_summary": "Legacy block must not be a second source",
        })
        legacy_version.action_publish()

        self.assertTrue(action)
        self.assertEqual(self.runtime._mapping_navigation_actions("stock.picking"), [])

    def test_inactive_central_mapping_does_not_expose_actions(self):
        self._publish_navigation_mapping("""```wd_agent_actions
[]
```""")
        mapping = self.env["wd.agent.knowledge.document"].search([
            ("code", "=", "mapping.navigation_actions"),
        ], limit=1)
        mapping.write({"active": False})
        self.assertEqual(self.runtime._mapping_navigation_actions("stock.picking"), [])

    def test_runtime_base_url_prefers_browser_origin_and_logs_config_mismatch(self):
        self.env["ir.config_parameter"].sudo().set_param("web.base.url", "https://configured.example.test/path")
        fake_request = SimpleNamespace(
            httprequest=SimpleNamespace(
                host_url="http://odoo-internal:8069/",
                headers={"Origin": "http://127.0.0.1:8070"},
            ),
        )
        with patch("odoo.http.request", fake_request), patch(
            "odoo.addons.wd_agent.models.agent_runtime.log_runtime_event"
        ) as log_event:
            result = self.runtime._resolve_runtime_public_base_url("test-run")
        self.assertEqual(result, "http://127.0.0.1:8070")
        events = [call.args[1] for call in log_event.call_args_list]
        mismatch = next(item for item in events if item.get("event") == "runtime_base_url_origin_mismatch")
        self.assertEqual(mismatch["configured_origin"], "https://configured.example.test")
        self.assertEqual(mismatch["browser_origin"], "http://127.0.0.1:8070")
        self.assertEqual(mismatch["request_origin"], "http://odoo-internal:8069")
        self.assertEqual(mismatch["effective_origin"], "http://127.0.0.1:8070")

    def test_runtime_base_url_uses_controller_captured_origin_after_sse_request_scope(self):
        self.env["ir.config_parameter"].sudo().set_param("web.base.url", "http://localhost:8091")
        runtime = self.runtime.with_context(
            _wd_agent_runtime_browser_origin="http://127.0.0.1:8070",
            _wd_agent_runtime_request_origin="http://127.0.0.1:8070/",
        )
        with patch("odoo.http.request", None), patch(
            "odoo.addons.wd_agent.models.agent_runtime.log_runtime_event"
        ) as log_event:
            result = runtime._resolve_runtime_public_base_url("test-sse-run")
        self.assertEqual(result, "http://127.0.0.1:8070")
        event = next(
            call.args[1] for call in log_event.call_args_list
            if call.args[1].get("event") == "runtime_base_url_origin_mismatch"
        )
        self.assertEqual(event["configured_origin"], "http://localhost:8091")
        self.assertEqual(event["browser_origin"], "http://127.0.0.1:8070")

    def test_runtime_url_instructions_use_canonical_record_route(self):
        self.assertIn("`{Base URL}/odoo/action-{action_id}/{record_id}`", _INSTRUCTIONS)
        self.assertIn("do not invoke a Python Worker solely to sort or limit source records", _INSTRUCTIONS)

    def test_search_records_contract_exposes_orm_query_window(self):
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )
        tools = {item["name"]: item for item in self.runtime._tool_definitions(include_ci=False)}
        parameters = tools["search_records"]["parameters"]["properties"]
        self.assertTrue({"order", "limit", "offset", "result_mode"}.issubset(parameters))
        self.assertEqual(parameters["result_mode"]["enum"], ["sample", "local"])

    def test_local_dataset_honors_order_limit_offset_and_retains_window(self):
        token = f"url-window-{uuid.uuid4().hex}"
        Partner = self.env["res.partner"]
        Partner.create([{"name": f"{token}-A"}, {"name": f"{token}-B"}, {"name": f"{token}-C"}])
        run_key = f"url-window-{uuid.uuid4().hex}"
        result = self.runtime._search_records({
            "model": "res.partner",
            "domain": [("name", "ilike", token)],
            "order": "name desc, id desc",
            "limit": 2,
            "offset": 1,
            "result_mode": "local",
            "columns": [{"key": "name", "label": "Name", "type": "char", "source": "name"}],
        }, local_results={}, run_key=run_key)
        self.assertEqual(result["source_count"], 2)
        self.assertEqual(result["source_query"]["order"], "name desc, id desc")
        self.assertEqual(result["source_query"]["limit"], 2)
        self.assertEqual(result["source_query"]["offset"], 1)
        self.assertTrue(result["source_query"]["complete"])
        self.assertEqual(result["source_query"]["completeness_scope"], "query_window")
        header = self.result_sets._get_header_internal(result["result_ref"], run_key=run_key)
        self.assertEqual(header.schema_json["source_query"], result["source_query"])
        rows = self.rows.search([("result_set_id", "=", header.id)], order="sequence asc")
        self.assertEqual([row.char_01 for row in rows], [f"{token}-B", f"{token}-A"])

        derived = self.runtime._transform_result({"result_ref": result["result_ref"]}, run_key=run_key)
        derived_header = self.result_sets._get_header_internal(derived["result_ref"], run_key=run_key)
        self.assertEqual(derived_header.schema_json["source_query"], result["source_query"])

    def test_describe_model_finds_existing_stock_picking_action_from_mapping(self):
        action = self.env.ref("stock.action_picking_tree_all")
        mapping = self._publish_navigation_mapping("""```wd_agent_actions
[
  {"model": "stock.picking", "scenario": "stock picking records", "action_xmlid": "stock.action_picking_tree_all"}
]
```""")

        entries = self.runtime._mapping_navigation_actions("stock.picking")
        matching = [item for item in entries if item["mapping_code"] == mapping.code]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["action_id"], action.id)
        self.assertEqual(matching[0]["model"], "stock.picking")
        self.assertEqual(matching[0]["scenario"], "stock picking records")
