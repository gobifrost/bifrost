"""
Contract Tests for Workflow Execution API
Tests request/response models for workflow execution endpoint
"""


import pytest
from pydantic import ValidationError

from src.models import ErrorResponse, WorkflowExecutionRequest, WorkflowExecutionResponse


# Note: Models use snake_case (e.g., workflow_id, input_data, execution_id)
# This matches the OpenAPI/TypeScript schema


class TestWorkflowExecutionRequest:
    """Test WorkflowExecutionRequest validation"""

    def test_execution_request_missing_workflow_id(self):
        """Test that either workflow_id or code is required"""
        with pytest.raises(ValidationError) as exc_info:
            WorkflowExecutionRequest()

        errors = exc_info.value.errors()
        assert any("Either 'workflow_id' or 'code' must be provided" in str(e) for e in errors)


class TestWorkflowExecutionResponse:
    """Test WorkflowExecutionResponse validation"""

    def test_response_required_fields(self):
        """Test that execution_id and status are required"""
        with pytest.raises(ValidationError) as exc_info:
            WorkflowExecutionResponse(
                execution_id="exec-123"
            )

        errors = exc_info.value.errors()
        assert any(e['loc'] == ('status',) for e in errors)


class TestErrorResponse:
    """Test ErrorResponse model"""

    def test_error_response_required_fields(self):
        """Test that error and message are required"""
        with pytest.raises(ValidationError) as exc_info:
            ErrorResponse(error="NotFound")

        errors = exc_info.value.errors()
        assert any(e['loc'] == ('message',) for e in errors)
