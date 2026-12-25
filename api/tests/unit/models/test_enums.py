from src.models.enums import ExecutionStatus


def test_execution_status_wire_values():
    """These strings are stored on execution rows and sent to clients."""
    assert {status.name: status.value for status in ExecutionStatus} == {
        "SCHEDULED": "Scheduled",
        "PENDING": "Pending",
        "RUNNING": "Running",
        "SUCCESS": "Success",
        "FAILED": "Failed",
        "TIMEOUT": "Timeout",
        "STUCK": "Stuck",
        "COMPLETED_WITH_ERRORS": "CompletedWithErrors",
        "CANCELLING": "Cancelling",
        "CANCELLED": "Cancelled",
    }
