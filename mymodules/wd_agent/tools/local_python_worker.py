"""One-shot Python worker for processing already materialized local datasets.

This process intentionally does not import Odoo or receive an ORM Environment.
It talks to its parent over JSON-lines stdin/stdout for temporary dataset pages
and result-row batches only.
"""

import datetime as _datetime
import itertools as _itertools
import json as _json
import math as _math
import resource as _resource
import sys as _sys
import traceback as _traceback


_MAX_FRAME_BYTES = 32 * 1024 * 1024
_MAX_PAGE_SIZE = 500
_MAX_WRITE_BATCH = 500
_CPU_SECONDS = 30


def _apply_resource_limits():
    limits = (
        (getattr(_resource, "RLIMIT_CPU", None), _CPU_SECONDS),
        (getattr(_resource, "RLIMIT_FSIZE", None), 0),
        (getattr(_resource, "RLIMIT_CORE", None), 0),
        (getattr(_resource, "RLIMIT_NOFILE", None), 32),
    )
    for limit_name, soft_limit in limits:
        if limit_name is None:
            continue
        current_soft, current_hard = _resource.getrlimit(limit_name)
        infinity = _resource.RLIM_INFINITY
        applied_hard = soft_limit if current_hard == infinity else min(current_hard, soft_limit)
        applied_soft = soft_limit if current_soft == infinity else min(current_soft, soft_limit)
        applied_soft = min(applied_soft, applied_hard)
        _resource.setrlimit(limit_name, (applied_soft, applied_hard))


def _json_default(value):
    if isinstance(value, (_datetime.datetime, _datetime.date)):
        return value.isoformat()
    raise TypeError(f"Unsupported output type: {type(value).__name__}")


def _read_frame(stream):
    line = stream.readline(_MAX_FRAME_BYTES + 1)
    if not line:
        raise EOFError("The local execution channel closed.")
    if len(line) > _MAX_FRAME_BYTES or not line.endswith(b"\n"):
        raise ValueError("A local execution message exceeded its size limit.")
    return _json.loads(line)


def _write_frame(stream, payload):
    encoded = _json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
        default=_json_default,
    ).encode("utf-8") + b"\n"
    if len(encoded) > _MAX_FRAME_BYTES:
        raise ValueError("A local execution message exceeded its size limit.")
    stream.write(encoded)
    stream.flush()


def main():
    protocol_in = _sys.stdin.buffer
    protocol_out = _sys.stdout.buffer
    # 丢弃脚本的 print 输出，确保 stdout 始终只承载父进程协议。
    _sys.stdout = _sys.stderr

    request = _read_frame(protocol_in)
    if request.get("type") != "start" or not isinstance(request.get("script"), str):
        _write_frame(protocol_out, {"type": "worker_error", "error_type": "invalid_start_request"})
        return 2

    try:
        _apply_resource_limits()
    except Exception as exc:
        _write_frame(protocol_out, {
            "type": "worker_error",
            "error_type": "resource_limit_setup_failed",
            "exception_type": type(exc).__name__,
        })
        return 3

    call_seq = 0
    result_started = False
    result_finished = False

    def rpc(operation, **arguments):
        nonlocal call_seq, result_started, result_finished
        if result_finished:
            raise RuntimeError("The result output has already been finished.")
        call_seq += 1
        call_id = str(call_seq)
        _write_frame(protocol_out, {
            "type": "rpc",
            "call_id": call_id,
            "operation": operation,
            "arguments": arguments,
        })
        response = _read_frame(protocol_in)
        if response.get("type") != "rpc_result" or response.get("call_id") != call_id:
            raise RuntimeError("The local execution channel returned an invalid response.")
        if response.get("error"):
            error = response["error"]
            raise RuntimeError(error.get("message") or "The local dataset operation failed.")
        if operation == "start_result":
            if result_started:
                raise RuntimeError("Only one output dataset may be created per script.")
            result_started = True
        elif operation == "finish_result":
            if not result_started:
                raise RuntimeError("An output dataset must be started first.")
            result_finished = True
        return response.get("value")

    def dataset_schema(result_ref):
        return rpc("dataset_schema", result_ref=result_ref)

    def dataset_rows(result_ref, page_size=_MAX_PAGE_SIZE):
        if type(page_size) is not int or not 1 <= page_size <= _MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {_MAX_PAGE_SIZE}.")
        offset = 0
        while True:
            page = rpc(
                "dataset_page",
                result_ref=result_ref,
                offset=offset,
                limit=page_size,
            )
            rows = page.get("rows") or []
            yield from rows
            offset += len(rows)
            if not rows and page.get("has_more"):
                raise RuntimeError("The local dataset page was empty before the declared row count was reached.")
            if not page.get("has_more"):
                break

    def start_result(columns, order_by=None):
        return rpc("start_result", columns=columns, order_by=order_by or [])

    def write_rows(rows):
        if not hasattr(rows, "__iter__"):
            raise TypeError("write_rows expects an iterable of row dictionaries.")
        written = 0
        iterator = iter(rows)
        while True:
            batch = list(_itertools.islice(iterator, _MAX_WRITE_BATCH))
            if not batch:
                break
            result = rpc("write_rows", rows=batch)
            written += result.get("written_count", len(batch))
        return written

    def finish_result():
        return rpc("finish_result")

    namespace = {
        "result_refs": list(request.get("result_refs") or []),
        "dataset_schema": dataset_schema,
        "dataset_rows": dataset_rows,
        "start_result": start_result,
        "write_rows": write_rows,
        "finish_result": finish_result,
        "datetime": _datetime,
        "math": _math,
    }
    try:
        exec(compile(request["script"], "<bee-smart-agent-script>", "exec"), namespace, namespace)
        if not result_finished:
            raise RuntimeError("The script did not finish an output dataset.")
        _write_frame(protocol_out, {
            "type": "script_completed",
            "rpc_count": call_seq,
        })
        return 0
    except BaseException as exc:
        frames = [
            {"file": item.filename, "line": item.lineno, "function": item.name}
            for item in _traceback.extract_tb(exc.__traceback__, limit=8)
        ]
        try:
            _write_frame(protocol_out, {
                "type": "script_failed",
                "exception_type": type(exc).__name__,
                "frames": frames,
                "rpc_count": call_seq,
            })
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
