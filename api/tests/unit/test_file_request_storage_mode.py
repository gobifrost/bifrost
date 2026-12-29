"""Storage modes accepted by the file API request models."""

import pytest

from src.routers.files import (
    FileDeleteRequest,
    FileExistsRequest,
    FileListRequest,
    FileReadRequest,
    FileWriteRequest,
)


@pytest.mark.parametrize(
    ("model", "body"),
    [
        (FileReadRequest, {"path": "example.txt"}),
        (FileWriteRequest, {"path": "example.txt", "content": "example"}),
        (FileDeleteRequest, {"path": "example.txt"}),
        (FileListRequest, {}),
        (FileExistsRequest, {"path": "example.txt"}),
    ],
)
def test_file_request_storage_mode(model, body):
    assert model(**body).mode == "cloud"
    assert model(**body, mode="cloud").mode == "cloud"
    assert model.model_json_schema()["properties"]["mode"]["const"] == "cloud"
