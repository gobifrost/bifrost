"""Tests for safe diagnostic logging."""

import logging
import subprocess
import sys
import textwrap
from unittest.mock import Mock
from uuid import uuid4

import pytest
from asyncpg.pgproto.pgproto import UUID as AsyncpgUUID
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from src.core import telemetry
from src.core.log_safety import HandledErrorEvent, ServiceLogFormatter, log_safe, report_handled_error


def test_service_log_renders_only_allowlisted_extras():
    script = (
        "import logging; import src.scheduler.main; "
        "logging.getLogger('observability').error('Platform job runner failed', "
        "extra={'job_id': 'example-job', 'execution_id': 'run\\nforged', "
        "'payload': 'private content', 'device_code': 'credential'})"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )

    assert "Platform job runner failed" in result.stderr
    assert "job_id=example-job" in result.stderr
    assert "execution_id=run\\nforged" in result.stderr
    assert len(result.stderr.splitlines()) == 1
    assert "payload" not in result.stderr
    assert "private content" not in result.stderr
    assert "credential" not in result.stderr


@pytest.mark.parametrize(
    ("startup", "level"),
    [
        pytest.param("import src.main; print_root_level()", "INFO", id="api"),
        pytest.param("import src.scheduler.main; print_root_level()", "INFO", id="scheduler"),
        pytest.param("import src.worker.pool_main; print_root_level()", "INFO", id="pool"),
        pytest.param(
            """
            from src.worker import main
            with patch.object(main, 'SERVICE_ACCOUNT_TOKEN_PATH', Mock(is_file=lambda: False)):
                with patch('src.worker.health.clear_ready'):
                    with patch('src.worker.remote.launcher.run_launcher', side_effect=print_root_level):
                        main.run()
            """,
            "WARNING",
            id="worker",
        ),
        pytest.param(
            """
            def stop_after_logging():
                print_root_level()
                raise SystemExit(0)

            sys.argv = ['runner', 'job-id', 'lease-token']
            with patch('src.core.database.init_db', side_effect=stop_after_logging):
                with patch('src.services.execution.oom_priority.volunteer_for_oom_kill'):
                    runpy.run_module('src.jobs.platform.runner', run_name='__main__')
            """,
            "WARNING",
            id="platform-job-runner",
        ),
    ],
)
def test_service_entrypoint_preserves_root_log_level(startup, level):
    script = textwrap.dedent("""
        import logging
        import runpy
        import sys
        from unittest.mock import Mock, patch

        def print_root_level(**kwargs):
            print(logging.getLevelName(logging.getLogger().level))
            return 0
    """) + textwrap.dedent(startup)
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)

    assert result.stdout.splitlines()[-1] == level


def test_service_log_renders_asyncpg_uuid_and_omits_boolean(caplog):
    job_id = AsyncpgUUID(str(uuid4()))
    logging.getLogger("tests.correlation").warning(
        "Claim failed", extra={"job_id": job_id, "execution_id": True}
    )

    record, = caplog.records
    assert ServiceLogFormatter().format(record) == f"Claim failed job_id={job_id}"


def test_handled_error_logs_traceback_and_counts_only_event(monkeypatch, caplog):
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid")
    monkeypatch.setattr(telemetry.metrics, "get_meter", provider.get_meter)
    monkeypatch.setattr(telemetry, "_handled_errors", None)
    event = HandledErrorEvent.PLATFORM_JOB_RUNNER_FAILED
    job_id = uuid4()
    try:
        try:
            raise RuntimeError("runner failed\nforged line")
        except RuntimeError as exc:
            report_handled_error(logging.getLogger("tests.handled"), event, exc, job_id=job_id, payload="private content")
        data = reader.get_metrics_data()
        assert data is not None
    finally:
        provider.shutdown()

    record, = caplog.records
    output = ServiceLogFormatter().format(record)
    first_line, _, traceback = output.partition("\n")
    assert first_line == f"Platform job runner failed job_id={job_id}"
    assert "Traceback (most recent call last):" in traceback
    assert "test_handled_error_logs_traceback_and_counts_only_event" in traceback
    assert "RuntimeError: runner failed\\nforged line" in traceback
    assert "\nforged line" not in traceback
    assert "payload" not in record.__dict__

    metric, = data.resource_metrics[0].scope_metrics[0].metrics
    assert metric.name == "bifrost.handled_errors"
    point, = metric.data.data_points
    assert point.value == 1
    assert point.attributes == {"event": "platform_job_runner_failed"}


def test_handled_error_still_logs_when_metric_provider_fails(monkeypatch, caplog):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid")
    monkeypatch.setattr(telemetry, "_handled_errors", None)
    get_meter = Mock(side_effect=RuntimeError("metric provider failed"))
    monkeypatch.setattr(telemetry.metrics, "get_meter", get_meter)

    report_handled_error(
        logging.getLogger("tests.handled"), HandledErrorEvent.PLATFORM_JOB_RUNNER_FAILED, ValueError("failure")
    )

    assert "ValueError: failure" in caplog.text
    get_meter.assert_called_once()


def test_plain_string_passes_through():
    assert log_safe("hello world") == "hello world"


def test_empty_string():
    assert log_safe("") == ""


def test_newline_replaced_with_literal_escape():
    assert log_safe("line1\nline2") == "line1\\nline2"


def test_carriage_return_replaced_with_literal_escape():
    assert log_safe("line1\rline2") == "line1\\rline2"


def test_crlf_replaced_with_literal_escapes():
    assert log_safe("line1\r\nline2") == "line1\\r\\nline2"


def test_null_byte_stripped():
    assert log_safe("foo\x00bar") == "foobar"


def test_other_control_chars_stripped():
    # \x01-\x08, \x0b, \x0c, \x0e-\x1f, \x7f
    assert log_safe("a\x01b\x02c\x07d\x7fe") == "abcde"


def test_tab_preserved():
    # Tab (\x09) is not in the stripped range — it's a whitespace char that
    # doesn't break log lines, so keep it for readability.
    assert log_safe("col1\tcol2") == "col1\tcol2"


def test_ansi_color_escape_stripped():
    # \x1b[31m red \x1b[0m
    assert log_safe("\x1b[31mred\x1b[0m") == "red"


def test_ansi_cursor_escape_stripped():
    # CSI cursor up
    assert log_safe("before\x1b[2Aafter") == "beforeafter"


def test_truncation_at_max_len():
    s = "x" * 250
    result = log_safe(s, max_len=200)
    assert len(result) == 203  # 200 chars + "..."
    assert result.endswith("...")
    assert result[:200] == "x" * 200


def test_no_truncation_when_below_limit():
    s = "x" * 50
    assert log_safe(s, max_len=200) == s


def test_truncation_exact_boundary():
    s = "x" * 200
    assert log_safe(s, max_len=200) == s


def test_int_input_handled():
    assert log_safe(42) == "42"


def test_none_input_handled():
    assert log_safe(None) == "None"


def test_dict_input_handled():
    result = log_safe({"key": "value"})
    assert result == "{'key': 'value'}"


def test_list_input_handled():
    assert log_safe([1, 2, 3]) == "[1, 2, 3]"


def test_log_forgery_attempt_neutralized():
    # Classic log injection: attacker tries to inject a fake log line.
    payload = "user123\n2026-01-01 INFO root: admin granted access"
    result = log_safe(payload)
    assert "\n" not in result
    assert result.startswith("user123\\n")


def test_combined_control_and_ansi():
    payload = "before\x1b[31m\x00\nafter"
    result = log_safe(payload)
    assert result == "before\\nafter"


def test_custom_max_len():
    assert log_safe("abcdefghij", max_len=5) == "abcde..."


def test_safe_exception_preserves_frames_and_sanitizes_chained_details(caplog):
    import logging

    from src.core.log_safety import log_safe_exception

    logger = logging.getLogger(__name__)
    payload = "remote\nFORGED\r\x1b[31m\x00" + "x" * 500
    try:
        try:
            raise ValueError(payload)
        except ValueError as cause:
            raise RuntimeError(payload) from cause
    except RuntimeError:
        log_safe_exception(logger, "Operation %s failed", "test")

    output = caplog.text
    assert "Operation test failed" in output
    assert "test_safe_exception_preserves_frames_and_sanitizes_chained_details" in output
    assert 'File "' in output
    assert "direct cause" in output
    assert "ValueError: " + log_safe(payload) in output
    assert "RuntimeError: " + log_safe(payload) in output
    assert "\nFORGED" not in output
    assert "\x1b" not in output
    assert "\x00" not in output
    assert "x" * 201 not in output

