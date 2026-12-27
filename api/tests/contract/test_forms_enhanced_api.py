"""
Contract tests for Enhanced Forms API (User Story 1 & 2)
Tests our own validation rules for uploads, data provider inputs, and field references
"""

import pytest
from pydantic import ValidationError

from src.models import (
    DataProviderInputConfig,
    DataProviderInputMode,
    FileUploadRequest,
    FileUploadResponse,
    FormFieldType,
    FormSchema,
)
# Import Pydantic models from contracts (not ORM models)
from src.models.contracts.forms import FormField


class TestFileUploadAPI:
    """Test validation for FileUpload request/response models"""

    def test_file_upload_request_missing_fields(self):
        """Test that all FileUploadRequest fields are required"""
        with pytest.raises(ValidationError) as exc_info:
            FileUploadRequest(
                file_name="test.pdf"
                # Missing: content_type, file_size
            )

        errors = exc_info.value.errors()
        required_fields = {"content_type", "file_size"}
        missing_fields = {e["loc"][0] for e in errors if e["type"] == "missing"}
        assert required_fields.issubset(missing_fields)

    def test_file_upload_response_missing_fields(self):
        """Test that all FileUploadResponse fields are required"""
        with pytest.raises(ValidationError) as exc_info:
            FileUploadResponse(
                upload_url="https://storage.blob.core.windows.net/uploads/file.pdf"
                # Missing: blob_uri, expires_at, file_metadata
            )

        errors = exc_info.value.errors()
        required_fields = {"blob_uri", "expires_at", "file_metadata"}
        missing_fields = {e["loc"][0] for e in errors if e["type"] == "missing"}
        assert required_fields.issubset(missing_fields)


class TestDataProviderInputsValidation:
    """T020: Contract test for POST /api/forms with dataProviderInputs validation"""

    def test_data_provider_inputs_without_data_provider_cleared(self):
        """
        Test that data_provider_inputs is silently cleared when data_provider_id is not set.

        Expected behavior:
        - Setting data_provider_inputs without data_provider_id silently clears the inputs
          (handles the edge case where a data provider was deleted via FK SET NULL)
        """
        field = FormField(
            name="invalid_field",
            label="Invalid Field",
            type=FormFieldType.SELECT,
            required=False,
            # No data_provider_id set!
            data_provider_inputs={
                "param": DataProviderInputConfig(
                    mode=DataProviderInputMode.STATIC,
                    value="test"
                )
            }
        )

        # Validator silently clears data_provider_inputs when no data_provider_id
        assert field.data_provider_inputs is None

    @pytest.mark.parametrize("mode,own_field", [
        ("static", "value"),
        ("fieldRef", "field_name"),
        ("expression", "expression"),
    ])
    def test_input_mode_takes_exactly_its_own_field(self, mode, own_field):
        """Each mode requires its own field and rejects the other modes' fields."""
        config = DataProviderInputConfig.model_validate({"mode": mode, own_field: "x"})
        assert getattr(config, own_field) == "x"

        with pytest.raises(ValidationError, match=f"{own_field} required for {mode} mode"):
            DataProviderInputConfig.model_validate({"mode": mode})

        for other in {"value", "field_name", "expression"} - {own_field}:
            with pytest.raises(ValidationError, match=f"only {own_field} should be set for {mode} mode"):
                DataProviderInputConfig.model_validate({"mode": mode, own_field: "x", other: "y"})


class TestFormSchemaFieldReferences:
    """Names tie a form's fields to workflow inputs and to each other"""

    def test_duplicate_field_names_are_rejected(self):
        field = {"name": "email", "label": "Email", "type": "text"}
        with pytest.raises(ValidationError, match="Field names must be unique"):
            FormSchema.model_validate({"fields": [field, field]})

    def test_auto_fill_may_only_target_fields_in_the_form(self):
        company = {
            "name": "company", "label": "Company", "type": "select",
            "auto_fill": {"employee_count": "recommended_employee_count"},
        }
        count = {"name": "employee_count", "label": "Employees", "type": "number"}

        schema = FormSchema.model_validate({"fields": [company, count]})
        assert schema.fields[0].auto_fill == {"employee_count": "recommended_employee_count"}

        with pytest.raises(ValidationError, match="non-existent target field.*employee_count"):
            FormSchema.model_validate({"fields": [company]})
