"""Run inside the API image and exercise a fresh install through the client proxy."""

import os
import time

import httpx
import pyotp

SOURCE = '''from bifrost import workflow
import platform

@workflow(name="arm64_compose_smoke")
async def arm64_compose_smoke(message: str):
    return {"message": message, "arch": platform.machine(), "host": platform.node()}
'''


def login(client: httpx.Client) -> None:
    credentials = {
        "username": os.environ["BIFROST_DEFAULT_USER_EMAIL"],
        "password": os.environ["BIFROST_DEFAULT_USER_PASSWORD"],
    }
    login = client.post("/api/auth/login", data=credentials).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + login["mfa_token"]
    setup = client.post("/api/auth/mfa/setup").raise_for_status().json()
    code = pyotp.TOTP(setup["secret"]).now()
    verified = client.post("/api/auth/mfa/verify", json={"code": code}).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + verified["access_token"]
    print("Client proxy, login and MFA enrollment passed")


def register_workflow(client: httpx.Client) -> str:
    path = "workflows/arm64_compose_smoke.py"
    editor = "/api/files/editor/content"
    client.put(editor, json={"path": path, "content": SOURCE, "create_only": True}).raise_for_status()
    stored = client.get(editor, params={"path": path}).raise_for_status().json()
    if stored["content"] != SOURCE:
        raise RuntimeError("Workspace source did not round-trip through object storage")
    print("Workspace source round-trip passed")
    registration = {"path": path, "function_name": "arm64_compose_smoke"}
    return client.post("/api/workflows/register", json=registration).raise_for_status().json()["id"]


def execute_workflow(client: httpx.Client, workflow_id: str) -> None:
    payload = {"workflow_id": workflow_id, "input_data": {"message": "hello"}, "sync": False}
    submitted = client.post("/api/workflows/execute", json=payload).raise_for_status().json()
    execution_id = submitted["execution_id"]
    print(f"Submitted asynchronous workflow {execution_id}")
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        run = client.get(f"/api/executions/{execution_id}").raise_for_status().json()
        if run["status"] == "Success":
            break
        if run["status"] not in ("Pending", "Running"):
            raise RuntimeError(f"Workflow status {run['status']}, type {run.get('error_type')}")
        time.sleep(1)
    else:
        raise TimeoutError("Workflow did not finish")

    result = run["result"]
    if result["message"] != "hello" or result["arch"] != "aarch64":
        raise RuntimeError("Unexpected workflow output or architecture")
    if result["host"] not in os.environ["WORKER_HOSTS"].split(","):
        raise RuntimeError("Execution did not run on a Compose worker")
    print(f"Workflow succeeded on ARM64 worker {result['host']}")


if __name__ == "__main__":
    with httpx.Client(base_url="http://client", timeout=30, trust_env=False) as client:
        login(client)
        execute_workflow(client, register_workflow(client))
