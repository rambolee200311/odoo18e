"""Run generated Python over current-task local result sets only."""

import json
import logging
import os
import re
import selectors
import signal
import shutil
import subprocess
import sys
import sysconfig
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .runtime_logging import log_runtime_event
from .view_generator_utils import SafeToolExecutionError


_logger = logging.getLogger(__name__)
_PAGE_SIZE = 500
_MAX_FRAME_BYTES = 32 * 1024 * 1024
_MAX_COLUMNS = 32
_MAX_BATCH_SIZE = 500
_SCRIPT_WALL_SECONDS = 60
_SCRIPT_CPU_SECONDS = 30
_PODMAN_DEFAULT_TIMEOUT_SECONDS = 60
_PODMAN_CONTROL_TIMEOUT_SECONDS = 3
_STATEMENT_TIMEOUT = "8s"
_MEMORY_LIMIT_PATTERN = re.compile(r"[1-9][0-9]*[bBkKmMgG]?\Z")
_CPU_LIMIT_PATTERN = re.compile(r"(?:[1-9][0-9]*|[0-9]+\.[0-9]+)\Z")
_RESULT_KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_SLOT_PREFIX = {
    "char": "char",
    "url": "char",
    "integer": "integer",
    "float": "float",
    "date": "date",
    "datetime": "datetime",
    "boolean": "boolean",
}


class WdAgentLocalScriptExecutor(models.AbstractModel):
    _name = "wd.agent.local.script.executor"
    _description = "BeeSmart Agent Local Python Script Executor"

    @api.model
    def execute(self, result_refs, script, run_key=None):
        """Execute Python against persisted result refs, never business models."""
        self.env["wd.agent.access"]._require_local_data_workspace_enabled()
        if not isinstance(run_key, str) or not run_key:
            raise SafeToolExecutionError("invalid_run_context", "A current execution context is required.")
        if not isinstance(result_refs, list) or not result_refs or any(not isinstance(ref, str) or not ref for ref in result_refs):
            raise SafeToolExecutionError("invalid_result_refs", "One or more current-task result references are required.")
        if not isinstance(script, str) or not script.strip():
            raise SafeToolExecutionError("invalid_script", "A non-empty Python script is required.")
        if sys.platform == "darwin" and not shutil.which("sandbox-exec"):
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "The macOS execution sandbox is unavailable on this host.",
            )
        if sys.platform not in {"darwin", "linux"}:
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "The local Python worker is available through the macOS sandbox profile or the Linux Podman adapter.",
            )

        run_key = run_key.strip()
        started_at = time.monotonic()
        state = {
            "allowed_refs": set(result_refs),
            "headers": {},
            "output_header": None,
            "columns": None,
            "row_count": 0,
            "write_batches": 0,
            "dataset_rows": 0,
            "dataset_pages": 0,
            "rpc_count": 0,
            "finished": False,
            "permission_context": None,
        }
        try:
            with self.env.cr.savepoint():
                for result_ref in result_refs:
                    state["headers"][result_ref] = self._resolve_result_header(result_ref, run_key)
                self._run_worker(script, result_refs, state, run_key)
                if not state["finished"] or not state["output_header"]:
                    raise SafeToolExecutionError(
                        "script_output_missing",
                        "The script must create and finish one local result dataset.",
                    )
        except SafeToolExecutionError as exc:
            if exc.permission_context:
                state["permission_context"] = exc.permission_context
            elif exc.error_type in {"result_unavailable", "result_access_denied", "stale_resource"}:
                state["permission_context"] = {
                    "check_layer": "local_data_workspace_worker_rpc",
                    "model": "wd.agent.result.set", "field": "result_ref",
                    "operation": "read", "denial_reason": exc.error_type,
                    "condition": "worker RPC reference did not pass current-task Local Data Workspace scope checks",
                }
            log_runtime_event(_logger, {
                "event": "local_script_failed",
                "run_id": run_key,
                "error_type": exc.error_type,
                "elapsed_ms": round((time.monotonic() - started_at) * 1000),
            })
            raise
        except AccessError as exc:
            error_type = getattr(exc, "error_type", "result_unavailable")
            log_runtime_event(_logger, {
                "event": "local_script_failed",
                "run_id": run_key,
                "error_type": error_type,
                "elapsed_ms": round((time.monotonic() - started_at) * 1000),
            })
            raise SafeToolExecutionError(
                error_type, "One or more result references are unavailable.",
                permission_context=getattr(exc, "permission_context", None),
            ) from exc
        except Exception as exc:
            frames = [
                {"file": item.filename, "line": item.lineno, "function": item.name}
                for item in traceback.extract_tb(exc.__traceback__, limit=8)
            ]
            log_runtime_event(_logger, {
                "event": "local_script_failed",
                "run_id": run_key,
                "error_type": "script_execution_failed",
                "exception_type": type(exc).__name__,
                "frames": frames,
                "elapsed_ms": round((time.monotonic() - started_at) * 1000),
            })
            raise SafeToolExecutionError(
                "script_execution_failed",
                "The local Python script could not complete.",
                {"exception_type": type(exc).__name__},
            ) from exc

        elapsed_ms = round((time.monotonic() - started_at) * 1000)
        result = {
            "result_ref": state["output_header"].result_ref,
            "schema": self.env["wd.agent.runtime"]._public_schema(state["columns"]),
            "row_count": state["row_count"],
            "input_refs": len(result_refs),
            "dataset_rows_read": state["dataset_rows"],
            "dataset_pages_read": state["dataset_pages"],
            "orm_call_count": state["rpc_count"],
            "batch_count": state["write_batches"],
            "elapsed_ms": elapsed_ms,
        }
        log_runtime_event(_logger, {
            "event": "local_script_completed",
            "run_id": run_key,
            "result_ref": state["output_header"].result_ref,
            "input_refs": len(result_refs),
            "input_rows_read": state["dataset_rows"],
            "input_pages_read": state["dataset_pages"],
            "output_rows": state["row_count"],
            "worker_rpc_count": state["rpc_count"],
            "elapsed_ms": elapsed_ms,
        })
        return result

    @api.model
    def _resolve_result_header(self, result_ref, run_key):
        header = self.env["wd.agent.result.set"]._get_header_internal(result_ref, run_key=run_key)
        schema = header.schema_json or {}
        columns = schema.get("columns", []) if isinstance(schema, dict) else []
        if not columns or not isinstance(columns, list):
            raise SafeToolExecutionError("invalid_result_schema", "A script input must be a persisted typed result dataset.")
        return header

    @api.model
    def _public_dataset_schema(self, header):
        schema = header.schema_json or {}
        columns = schema.get("columns", []) if isinstance(schema, dict) else []
        return [
            {
                key: column[key]
                for key in ("key", "label", "type", "visible", "sortable", "searchable")
                if key in column
            }
            for column in columns
            if isinstance(column, dict)
        ]

    @api.model
    def _dataset_page(self, result_ref, offset, limit, state):
        if result_ref not in state["allowed_refs"]:
            raise SafeToolExecutionError("result_unavailable", "The script may read only the supplied result references.")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= _PAGE_SIZE:
            raise SafeToolExecutionError("invalid_dataset_page", "The dataset page request is invalid.")
        header = state["headers"].get(result_ref)
        if not header:
            raise SafeToolExecutionError("result_unavailable", "The result reference is unavailable.")
        # Worker 执行较长脚本时可能持有之前解析的 Header；每到分页边界都重新解析，
        # 确保 Worker 启动后仍检查资源过期时间、Owner 和 Run 范围。
        header = self.env["wd.agent.result.set"]._get_header_internal(
            result_ref, run_key=header.run_key, validate_source=False,
        )
        self.env["wd.agent.result.set"]._check_source_authorization(header)
        columns = self._public_dataset_schema(header)
        slots = [column.get("slot") for column in (header.schema_json or {}).get("columns", [])]
        if not columns or any(not isinstance(slot, str) for slot in slots):
            raise SafeToolExecutionError("invalid_result_schema", "The result dataset schema is unavailable.")

        started_at = time.monotonic()
        row_model = self.env["wd.agent.result.row"].sudo()
        domain = [
            ("result_set_id", "=", header.id),
            ("owner_id", "=", header.owner_id),
        ]
        slot_names = [column["slot"] for column in (header.schema_json or {}).get("columns", [])]
        with self._query_budget():
            records = row_model.search(domain, order="sequence asc, id asc", offset=offset, limit=limit)
            raw_rows = records.read(slot_names)

        rows = []
        schema_columns = (header.schema_json or {}).get("columns", [])
        for raw in raw_rows:
            row = {}
            for column in schema_columns:
                value = raw.get(column["slot"])
                if value is False and column.get("type") != "boolean":
                    value = None
                row[column["key"]] = value
            rows.append(row)

        state["dataset_rows"] += len(rows)
        state["dataset_pages"] += 1
        log_runtime_event(_logger, {
            "event": "local_script_dataset_page",
            "run_id": header.run_key,
            "result_ref": result_ref,
            "offset": offset,
            "limit": limit,
            "rows_returned": len(rows),
            "elapsed_ms": round((time.monotonic() - started_at) * 1000),
        })
        return {
            "rows": rows,
            "has_more": offset + len(rows) < header.row_count,
        }

    @api.model
    def _start_result(self, columns, order_by, run_key, state):
        if state["output_header"]:
            raise SafeToolExecutionError("multiple_script_outputs", "One script execution may create one output dataset.")
        normalized_columns = self._normalize_output_columns(columns)
        normalized_order = self.env["wd.agent.runtime"]._normalize_result_order_by(normalized_columns, order_by)
        header = self.env["wd.agent.result.set"]._create_internal(
            run_key=run_key,
            schema_json={"columns": normalized_columns, "order_by": normalized_order},
            authorization_manifest=self.env["wd.agent.result.set"]._merge_authorization_manifests(
                [item.authorization_manifest_json for item in state["headers"].values()]
            ),
        )
        state["output_header"] = header
        state["columns"] = normalized_columns
        return {"started": True}

    @api.model
    def _normalize_output_columns(self, columns):
        if not isinstance(columns, list) or not columns or len(columns) > _MAX_COLUMNS:
            raise SafeToolExecutionError("invalid_output_schema", "The output schema must contain between 1 and 32 columns.")
        normalized = []
        seen = set()
        for index, column in enumerate(columns, start=1):
            if not isinstance(column, dict):
                raise SafeToolExecutionError("invalid_output_schema", "Each output column must be an object.")
            if set(column) - {"key", "label", "type", "visible", "sortable", "searchable"}:
                raise SafeToolExecutionError("invalid_output_schema", "An output column contains unsupported schema properties.")
            key, label, column_type = column.get("key"), column.get("label"), column.get("type")
            if not isinstance(key, str) or not _RESULT_KEY_PATTERN.fullmatch(key) or key in seen:
                raise SafeToolExecutionError("invalid_output_schema", "Output column keys must be unique identifiers.")
            if not isinstance(label, str) or not label.strip():
                raise SafeToolExecutionError("invalid_output_schema", "Each output column needs a display label.", {"column": key})
            if column_type not in _SLOT_PREFIX:
                raise SafeToolExecutionError("invalid_output_schema", "The output column type is unsupported.", {"column": key})
            item = {
                "key": key,
                "label": label.strip(),
                "type": column_type,
                "slot": f"{_SLOT_PREFIX[column_type]}_{index:02d}",
                "visible": column.get("visible", True),
                "sortable": column.get("sortable", True),
                "searchable": column.get("searchable", True),
            }
            if any(type(item[name]) is not bool for name in ("visible", "sortable", "searchable")):
                raise SafeToolExecutionError("invalid_output_schema", "Output display flags must be Boolean.", {"column": key})
            seen.add(key)
            normalized.append(item)
        if not any(column["visible"] for column in normalized):
            raise SafeToolExecutionError("invalid_output_schema", "At least one output column must be visible.")
        return normalized

    @api.model
    def _write_result_rows(self, rows, state, run_key):
        if not state["output_header"] or state["finished"]:
            raise SafeToolExecutionError("result_output_state", "Start an output dataset before writing rows.")
        if not isinstance(rows, list) or not rows or len(rows) > _MAX_BATCH_SIZE:
            raise SafeToolExecutionError("invalid_output_batch", "Output rows must be a non-empty batch of at most 500 rows.")
        columns = state["columns"]
        expected_keys = {column["key"] for column in columns}
        slot_rows = []
        runtime = self.env["wd.agent.runtime"]
        for row in rows:
            if not isinstance(row, dict) or set(row) != expected_keys:
                raise SafeToolExecutionError("invalid_output_row", "Each output row must provide exactly the declared columns.")
            values = {}
            for column in columns:
                value = self._coerce_output_value(row[column["key"]], column)
                values[column["slot"]] = runtime._coerce_result_value(
                    value, column["type"], column, enforce_text_limit=True,
                )
            slot_rows.append(values)
        with self._query_budget():
            self.env["wd.agent.result.set"]._create_rows_internal(
                state["output_header"].result_ref,
                slot_rows,
                run_key=run_key,
            )
        state["row_count"] += len(slot_rows)
        state["write_batches"] += 1
        return {"written_count": len(slot_rows), "row_count": state["row_count"]}

    @api.model
    def _coerce_output_value(self, value, column):
        if value is None:
            if column["type"] == "boolean":
                raise SafeToolExecutionError(
                    "unsupported_boolean_null",
                    "The current result storage cannot distinguish a null Boolean from false.",
                    {"column": column["key"]},
                )
            return None
        if column["type"] == "date":
            if isinstance(value, date) and not isinstance(value, datetime):
                return fields.Date.to_string(value)
            if not isinstance(value, str):
                raise SafeToolExecutionError("output_type_mismatch", "Date output values must be ISO date strings or dates.", {"column": column["key"]})
            try:
                return fields.Date.to_string(date.fromisoformat(value))
            except (TypeError, ValueError) as exc:
                raise SafeToolExecutionError("output_type_mismatch", "A date output value is invalid.", {"column": column["key"]}) from exc
        if column["type"] == "datetime":
            if isinstance(value, datetime):
                parsed = value
            elif isinstance(value, str):
                try:
                    parsed = datetime.fromisoformat(value)
                except ValueError as exc:
                    raise SafeToolExecutionError("output_type_mismatch", "A datetime output value is invalid.", {"column": column["key"]}) from exc
            else:
                raise SafeToolExecutionError("output_type_mismatch", "Datetime output values must be ISO strings or datetimes.", {"column": column["key"]})
            if parsed.tzinfo is not None:
                raise SafeToolExecutionError("timezone_aware_datetime", "Datetime output must use Odoo's naive UTC representation.", {"column": column["key"]})
            return fields.Datetime.to_string(parsed)
        return value

    @api.model
    def _finish_result(self, state):
        if not state["output_header"] or state["finished"]:
            raise SafeToolExecutionError("result_output_state", "An output dataset must be started and finished once.")
        state["finished"] = True
        return {"row_count": state["row_count"]}

    @contextmanager
    def _query_budget(self):
        """Apply a per-statement DB bound to internal temporary-result access."""
        with self.env.cr.savepoint():
            self.env.cr.execute("SHOW statement_timeout")
            previous_timeout = self.env.cr.fetchone()[0]
            self.env.cr.execute(f"SET LOCAL statement_timeout = '{_STATEMENT_TIMEOUT}'")
            try:
                yield
            finally:
                self.env.cr.execute("SELECT set_config('statement_timeout', %s, true)", (previous_timeout,))

    @api.model
    def _linux_worker_config(self):
        """Read administrator-owned settings for the rootless Podman launcher."""
        if os.geteuid() == 0:
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "The Linux Python worker must be launched by a non-root Odoo service user.",
            )
        params = self.env["ir.config_parameter"].sudo()
        podman_binary = params.get_param("wd_agent.worker_podman_binary") or shutil.which("podman")
        if not podman_binary or not Path(podman_binary).is_absolute() or not Path(podman_binary).is_file() or not os.access(podman_binary, os.X_OK):
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "The configured rootless Podman executable is unavailable.",
            )
        image = (params.get_param("wd_agent.worker_image") or "").strip()
        if not image or any(char.isspace() for char in image):
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "A preloaded local Python worker image must be configured.",
            )
        try:
            timeout_seconds = int(params.get_param(
                "wd_agent.worker_container_timeout_seconds",
                str(_PODMAN_DEFAULT_TIMEOUT_SECONDS),
            ))
        except (TypeError, ValueError):
            timeout_seconds = 0
        if timeout_seconds <= 0:
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "The rootless worker container must have a finite positive execution timeout.",
            )

        memory_limit = (params.get_param("wd_agent.worker_memory_limit") or "").strip()
        if memory_limit and not _MEMORY_LIMIT_PATTERN.fullmatch(memory_limit):
            raise SafeToolExecutionError("script_sandbox_unavailable", "The configured worker memory limit is invalid.")
        pids_limit = (params.get_param("wd_agent.worker_pids_limit") or "").strip()
        if pids_limit and (not pids_limit.isdecimal() or int(pids_limit) <= 0):
            raise SafeToolExecutionError("script_sandbox_unavailable", "The configured worker pids limit is invalid.")
        cpus_limit = (params.get_param("wd_agent.worker_cpus_limit") or "").strip()
        if cpus_limit and not _CPU_LIMIT_PATTERN.fullmatch(cpus_limit):
            raise SafeToolExecutionError("script_sandbox_unavailable", "The configured worker CPU limit is invalid.")
        if cpus_limit and float(cpus_limit) <= 0:
            raise SafeToolExecutionError("script_sandbox_unavailable", "The configured worker CPU limit must be positive.")

        return {
            "podman_binary": podman_binary,
            "image": image,
            "timeout_seconds": timeout_seconds,
            "memory_limit": memory_limit or None,
            "pids_limit": pids_limit or None,
            "cpus_limit": cpus_limit or None,
        }

    @api.model
    def _podman_environment(self, podman_binary):
        """Give the Podman client only the host variables needed for rootless mode."""
        env = {
            "PATH": os.pathsep.join((str(Path(podman_binary).parent), "/usr/bin", "/bin")),
            "LANG": "C.UTF-8",
        }
        for key in ("HOME", "XDG_RUNTIME_DIR"):
            value = os.environ.get(key)
            if value:
                env[key] = value
        return env

    @api.model
    def _require_local_worker_image(self, config):
        try:
            result = subprocess.run(
                [config["podman_binary"], "image", "exists", config["image"]],
                env=self._podman_environment(config["podman_binary"]),
                cwd="/",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                timeout=_PODMAN_CONTROL_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "The rootless Podman image store could not be checked.",
            ) from exc
        if result.returncode == 1:
            raise SafeToolExecutionError(
                "script_worker_image_unavailable",
                "The configured Python worker image is not present in the rootless Podman user's local image store.",
            )
        if result.returncode != 0:
            raise SafeToolExecutionError(
                "script_sandbox_unavailable",
                "The rootless Podman image store could not be checked.",
                {"podman_exit_code": result.returncode},
            )

    @api.model
    def _build_linux_worker_command(self, config, container_name):
        command = [
            config["podman_binary"], "run",
            "--rm",
            "--interactive",
            "--attach=stdin",
            "--attach=stdout",
            "--attach=stderr",
            "--pull=never",
            "--sig-proxy=true",
            "--timeout", str(config["timeout_seconds"]),
            "--name", container_name,
            "--network=none",
            "--read-only",
            "--cap-drop=all",
            "--security-opt=no-new-privileges",
        ]
        if config.get("memory_limit"):
            command.extend(("--memory", config["memory_limit"]))
        if config.get("pids_limit"):
            command.extend(("--pids-limit", config["pids_limit"]))
        if config.get("cpus_limit"):
            command.extend(("--cpus", config["cpus_limit"]))
        command.append(config["image"])
        return command

    @api.model
    def _inspect_linux_worker(self, config, container_name):
        try:
            exists = subprocess.run(
                [config["podman_binary"], "container", "exists", container_name],
                env=self._podman_environment(config["podman_binary"]),
                cwd="/",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                timeout=_PODMAN_CONTROL_TIMEOUT_SECONDS,
                check=False,
            )
            if exists.returncode == 1:
                return {"exists": False, "running": False, "exit_code": None}
            if exists.returncode != 0:
                return None
            inspected = subprocess.run(
                [
                    config["podman_binary"], "inspect",
                    "--format", "{{.State.Running}}:{{.State.ExitCode}}",
                    container_name,
                ],
                env=self._podman_environment(config["podman_binary"]),
                cwd="/",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                close_fds=True,
                timeout=_PODMAN_CONTROL_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if inspected.returncode != 0:
            return None
        match = re.fullmatch(r"(true|false):([0-9]+)\s*", inspected.stdout or "")
        if not match:
            return None
        return {
            "exists": True,
            "running": match.group(1) == "true",
            "exit_code": int(match.group(2)),
        }

    @api.model
    def _remove_linux_worker(self, config, container_name):
        try:
            result = subprocess.run(
                [config["podman_binary"], "rm", container_name],
                env=self._podman_environment(config["podman_binary"]),
                cwd="/",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                timeout=_PODMAN_CONTROL_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    @api.model
    def _finish_linux_worker(self, config, container_name, podman_return_code, run_key):
        """Confirm the worker stopped; keep a complete result if only cleanup failed."""
        container = self._inspect_linux_worker(config, container_name)
        if container is None or container.get("running"):
            raise SafeToolExecutionError(
                "script_worker_failed",
                "The worker container did not reach a confirmed stopped state.",
                {"podman_exit_code": podman_return_code},
            )
        if container.get("exists") and container.get("exit_code") != 0:
            raise SafeToolExecutionError(
                "script_worker_failed",
                "The worker container exited unsuccessfully after reporting completion.",
                {"podman_exit_code": podman_return_code, "worker_exit_code": container.get("exit_code")},
            )
        if not container.get("exists") and podman_return_code != 0:
        # 容器可能在异常退出后已被 `--rm` 自动删除；容器不存在本身
        # 不能证明 Worker 正常完成。
            raise SafeToolExecutionError(
                "script_worker_failed",
                "Podman reported a non-zero exit and the Worker exit status is unavailable.",
                {"podman_exit_code": podman_return_code},
            )

        removed = not container.get("exists") or self._remove_linux_worker(config, container_name)
        cleanup_status = "removed" if removed else "remove_failed_result_preserved"
        if not removed:
            log_runtime_event(_logger, {
                "event": "local_script_container_cleanup_failed",
                "run_id": run_key,
                "container_name": container_name,
                "result_preserved": True,
                "podman_exit_code": podman_return_code,
            })
        return cleanup_status

    @api.model
    def _best_effort_cleanup_linux_worker(self, config, container_name, run_key):
        container = self._inspect_linux_worker(config, container_name)
        if container is None:
            log_runtime_event(_logger, {
                "event": "local_script_container_cleanup_status_unknown",
                "run_id": run_key,
                "container_name": container_name,
            })
            return
        if not container.get("exists"):
            return
        if container.get("running"):
            try:
                stopped = subprocess.run(
                    [config["podman_binary"], "stop", "--time", "1", container_name],
                    env=self._podman_environment(config["podman_binary"]),
                    cwd="/",
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    timeout=_PODMAN_CONTROL_TIMEOUT_SECONDS,
                    check=False,
                )
                if stopped.returncode != 0:
                    raise OSError("Podman stop returned a non-zero exit code")
            except (OSError, subprocess.TimeoutExpired):
                log_runtime_event(_logger, {
                    "event": "local_script_container_stop_pending_native_timeout",
                    "run_id": run_key,
                    "container_name": container_name,
                })
                return
            container = self._inspect_linux_worker(config, container_name)
            if container is None:
                log_runtime_event(_logger, {
                    "event": "local_script_container_cleanup_status_unknown",
                    "run_id": run_key,
                    "container_name": container_name,
                })
                return
            if not container.get("exists") or container.get("running"):
                log_runtime_event(_logger, {
                    "event": "local_script_container_stop_pending_native_timeout",
                    "run_id": run_key,
                    "container_name": container_name,
                })
                return

        if not self._remove_linux_worker(config, container_name):
            log_runtime_event(_logger, {
                "event": "local_script_container_cleanup_failed",
                "run_id": run_key,
                "container_name": container_name,
                "result_preserved": False,
            })

    @api.model
    def _run_worker(self, script, result_refs, state, run_key):
        worker_path = Path(__file__).resolve().parents[1] / "tools" / "local_python_worker.py"
        container_name = None
        linux_config = None
        if sys.platform == "darwin":
            python_executable = Path(sys.executable).resolve()
            sandbox_executable = shutil.which("sandbox-exec")
            if not worker_path.is_file() or not sandbox_executable:
                raise SafeToolExecutionError("script_sandbox_unavailable", "The isolated Python worker is unavailable.")
            command = [
                sandbox_executable,
                "-p",
                self._sandbox_profile(worker_path, python_executable),
                str(python_executable),
                "-I",
                "-B",
                "-u",
                str(worker_path),
            ]
            child_env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        elif sys.platform == "linux":
            linux_config = self._linux_worker_config()
            self._require_local_worker_image(linux_config)
            container_name = "wd-agent-worker-" + uuid.uuid4().hex
            command = self._build_linux_worker_command(linux_config, container_name)
            child_env = self._podman_environment(linux_config["podman_binary"])
        else:
            raise SafeToolExecutionError("script_sandbox_unavailable", "No isolated Python worker is configured for this platform.")
        deadline = time.monotonic() + _SCRIPT_WALL_SECONDS
        started_at = time.monotonic()
        process = None
        selector = None
        linux_cleanup_checked = False
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd="/",
                env=child_env,
                close_fds=True,
                bufsize=0,
            )
            os.set_blocking(process.stdout.fileno(), False)
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ)
            buffer = bytearray()
            self._write_frame(process.stdin, {
                "type": "start",
                "script": script,
                "result_refs": result_refs,
            })
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SafeToolExecutionError("script_timeout", "The local Python script exceeded its wall-clock limit.")
                events = selector.select(timeout=remaining)
                if not events:
                    raise SafeToolExecutionError("script_timeout", "The local Python script exceeded its wall-clock limit.")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    return_code = process.poll()
                    raise SafeToolExecutionError(
                        "script_worker_failed",
                        "The isolated Python worker stopped without a completion result.",
                        {"exit_code": return_code},
                    )
                buffer.extend(chunk)
                if len(buffer) > _MAX_FRAME_BYTES:
                    raise SafeToolExecutionError("script_frame_too_large", "A local script message exceeded its size limit.")
                while b"\n" in buffer:
                    line, _, remainder = buffer.partition(b"\n")
                    buffer = bytearray(remainder)
                    if len(line) > _MAX_FRAME_BYTES:
                        raise SafeToolExecutionError("script_frame_too_large", "A local script message exceeded its size limit.")
                    try:
                        message = json.loads(line)
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise SafeToolExecutionError("script_protocol_error", "The isolated Python worker returned an invalid message.") from exc
                    message_type = message.get("type")
                    if message_type == "rpc":
                        response = self._handle_worker_rpc(message, result_refs, run_key, state)
                        self._write_frame(process.stdin, response)
                    elif message_type == "script_completed":
                        if not state["finished"]:
                            raise SafeToolExecutionError("script_output_missing", "The script did not finish an output dataset.")
                        return_code = process.wait(timeout=2)
                        if sys.platform == "linux":
                            self._finish_linux_worker(linux_config, container_name, return_code, run_key)
                            linux_cleanup_checked = True
                        elif return_code != 0:
                            raise SafeToolExecutionError(
                                "script_worker_failed",
                                "The isolated Python worker exited unsuccessfully after reporting completion.",
                                {"exit_code": return_code},
                            )
                        return {
                            "worker_elapsed_ms": round((time.monotonic() - started_at) * 1000),
                            "worker_rpc_count": message.get("rpc_count", state["rpc_count"]),
                        }
                    elif message_type == "script_failed":
                        raise SafeToolExecutionError(
                            "script_execution_failed",
                            "The local Python script failed.",
                            {
                                "exception_type": message.get("exception_type", "UnknownError"),
                                "frames": message.get("frames", []),
                            },
                            permission_context=state.get("permission_context"),
                        )
                    elif message_type == "worker_error":
                        raise SafeToolExecutionError("script_worker_failed", "The isolated Python worker rejected its start request.")
                    else:
                        raise SafeToolExecutionError("script_protocol_error", "The isolated Python worker returned an unknown message.")
        except SafeToolExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            raise SafeToolExecutionError("script_timeout", "The isolated Python worker did not exit after completion.") from exc
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise SafeToolExecutionError(
                "script_worker_failed",
                "The isolated Python worker could not complete its local data exchange.",
                {"exception_type": type(exc).__name__},
            ) from exc
        finally:
            if selector is not None:
                selector.close()
            if process is not None:
                if process.poll() is None:
                    try:
                        if sys.platform == "linux":
                            process.send_signal(signal.SIGTERM)
                        else:
                            process.kill()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        if sys.platform == "linux":
                            log_runtime_event(_logger, {
                                "event": "local_script_podman_client_stop_pending_native_timeout",
                                "run_id": run_key,
                                "container_name": container_name,
                            })
                if sys.platform == "linux" and container_name and not linux_cleanup_checked:
                    try:
                        self._best_effort_cleanup_linux_worker(linux_config, container_name, run_key)
                    except Exception:
                        log_runtime_event(_logger, {
                            "event": "local_script_container_cleanup_diagnostic_failed",
                            "run_id": run_key,
                            "container_name": container_name,
                        })
                for stream in (process.stdin, process.stdout):
                    try:
                        stream.close()
                    except Exception:
                        pass

    @api.model
    def _handle_worker_rpc(self, message, result_refs, run_key, state):
        call_id = message.get("call_id")
        operation = message.get("operation")
        arguments = message.get("arguments")
        state["rpc_count"] += 1
        try:
            if not isinstance(call_id, str) or not isinstance(arguments, dict):
                raise SafeToolExecutionError("script_protocol_error", "A script operation was malformed.")
            if operation == "dataset_schema":
                result_ref = arguments.get("result_ref")
                value = self._public_dataset_schema(self._input_header(result_ref, state))
            elif operation == "dataset_page":
                value = self._dataset_page(
                    arguments.get("result_ref"),
                    arguments.get("offset"),
                    arguments.get("limit"),
                    state,
                )
            elif operation == "start_result":
                value = self._start_result(arguments.get("columns"), arguments.get("order_by"), run_key, state)
            elif operation == "write_rows":
                value = self._write_result_rows(arguments.get("rows"), state, run_key)
            elif operation == "finish_result":
                value = self._finish_result(state)
            else:
                raise SafeToolExecutionError("unsupported_script_operation", "The script requested an unsupported local dataset operation.")
            return {"type": "rpc_result", "call_id": call_id, "value": value}
        except SafeToolExecutionError as exc:
            if exc.permission_context:
                state["permission_context"] = exc.permission_context
            elif exc.error_type in {"result_unavailable", "result_access_denied"}:
                state["permission_context"] = {
                    "check_layer": "local_data_workspace_worker_rpc",
                    "model": "wd.agent.result.set", "field": "result_ref",
                    "operation": "read", "denial_reason": exc.error_type,
                    "condition": "worker RPC reference did not pass current-task Local Data Workspace scope checks",
                }
            log_runtime_event(_logger, {
                "event": "local_script_operation_failed",
                "run_id": run_key,
                "operation_seq": state["rpc_count"],
                "operation": operation,
                "error_type": exc.error_type,
            })
            return {
                "type": "rpc_result",
                "call_id": call_id,
                "error": {"type": exc.error_type, "message": str(exc)},
            }
        except AccessError as exc:
            state["permission_context"] = getattr(exc, "permission_context", {
                "check_layer": "local_data_workspace_worker_rpc",
                "model": "wd.agent.result.set", "field": "result_ref",
                "operation": "read", "denial_reason": type(exc).__name__,
                "condition": "worker RPC attempted an internal Local Data Workspace read rejected by Odoo",
            })
            return {
                "type": "rpc_result",
                "call_id": call_id,
                "error": {"type": "result_unavailable", "message": "The result reference is unavailable."},
            }

    @api.model
    def _input_header(self, result_ref, state):
        if result_ref not in state["allowed_refs"]:
            raise SafeToolExecutionError(
                "result_unavailable", "The script may read only the supplied result references.",
                permission_context={
                    "check_layer": "local_data_workspace_worker_reference_scope",
                    "model": "wd.agent.result.set", "field": "result_ref",
                    "operation": "read", "denial_reason": "reference_not_in_current_task_input_set",
                    "condition": "requested result_ref must be one of the references supplied to execute_local_script",
                },
            )
        header = state["headers"].get(result_ref)
        if not header:
            raise SafeToolExecutionError(
                "result_unavailable", "The result reference is unavailable.",
                permission_context={
                    "check_layer": "local_data_workspace_owner_scope",
                    "model": "wd.agent.result.set", "field": "owner_id,run_key,expires_at",
                    "operation": "read", "denial_reason": "reference_not_resolved_for_current_owner_and_task",
                    "condition": "reference must be current-user owned, unexpired, and bound to this task",
                },
            )
        return header

    @api.model
    def _write_frame(self, stream, payload):
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
            default=self._json_default,
        ).encode("utf-8") + b"\n"
        if len(encoded) > _MAX_FRAME_BYTES:
            raise SafeToolExecutionError("script_frame_too_large", "A local script message exceeded its size limit.")
        stream.write(encoded)
        stream.flush()

    @api.model
    def _json_default(self, value):
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        raise TypeError(f"Unsupported local script message value: {type(value).__name__}")

    @api.model
    def _sandbox_profile(self, worker_path, python_executable):
        """macOS sandbox profile; this does not imply a cross-platform backend."""
        candidate_roots = [
            sysconfig.get_path("stdlib"),
            sysconfig.get_path("platstdlib"),
            sysconfig.get_path("purelib"),
            sysconfig.get_path("platlib"),
            sys.prefix,
            sys.base_prefix,
        ]
        roots = sorted({str(Path(root).resolve()) for root in candidate_roots if root and Path(root).exists()})
        profile = [
            "(version 1)",
            '(import "system.sb")',
            "(allow sysctl-read)",
            "(deny network*)",
            "(deny file-write*)",
        ]
        executable_paths = {str(python_executable)}
        # python.org 的 macOS 启动器会把可执行路径解析到 Python.app；
        # 只放行该发行版的实际解释器，不放行任意命令。
        python_app = Path(sys.base_prefix) / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
        if python_app.is_file():
            executable_paths.add(str(python_app.resolve()))
        for executable_path in sorted(executable_paths):
            profile.append(f"(allow process-exec (literal {self._seatbelt_quote(executable_path)}))")
        profile.append(f"(allow file-read* (literal {self._seatbelt_quote(str(worker_path))}))")
        for root in roots:
            quoted = self._seatbelt_quote(root)
            profile.append(f"(allow file-read* file-map-executable (subpath {quoted}))")

        # macOS 需要读取元数据才能遍历指定的运行时和 Worker 路径。
        # 除明确放行的 Python 根目录和 Worker 文件外，其他文件内容仍不可访问。
        metadata_paths = set()
        for target in [worker_path, python_executable, *[Path(root) for root in roots], *[Path(path) for path in executable_paths]]:
            current = target if target.is_dir() else target.parent
            while True:
                metadata_paths.add(str(current))
                if current == current.parent:
                    break
                current = current.parent
        for path in sorted(metadata_paths):
            profile.append(f"(allow file-read-metadata (literal {self._seatbelt_quote(path)}))")
        return " ".join(profile)

    @api.model
    def _seatbelt_quote(self, value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
