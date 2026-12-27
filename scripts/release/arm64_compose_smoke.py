"""Exercise a release Compose stack from its API container via the client proxy."""

import os
import time

import httpx
import pyotp

WORKFLOW_SOURCE = """from bifrost import workflow
import platform

@workflow(name="arm64_compose_smoke")
async def arm64_compose_smoke(message: str):
    return {"message": message, "arch": platform.machine(), "host": platform.node()}
"""


def smoke(client: httpx.Client) -> None:
    login = (
        client.post(
            "/api/auth/login",
            data={
                "username": os.environ["BIFROST_DEFAULT_USER_EMAIL"],
                "password": os.environ["BIFROST_DEFAULT_USER_PASSWORD"],
            },
        )
        .raise_for_status()
        .json()
    )
    client.headers["Authorization"] = f"Bearer {login['mfa_token']}"
    setup = client.post("/api/auth/mfa/setup").raise_for_status().json()
    verified = (
        client.post(
            "/api/auth/mfa/verify",
            json={"code": pyotp.TOTP(setup["secret"]).now()},
        )
        .raise_for_status()
        .json()
    )
    client.headers["Authorization"] = f"Bearer {verified['access_token']}"
    print("Client proxy, login and MFA enrollment passed", flush=True)

    path = "workflows/arm64_compose_smoke.py"
    client.put(
        "/api/files/editor/content",
        json={"path": path, "content": WORKFLOW_SOURCE, "create_only": True},
    ).raise_for_status()
    stored = (
        client.get("/api/files/editor/content", params={"path": path})
        .raise_for_status()
        .json()
    )
    if stored["content"] != WORKFLOW_SOURCE:
        raise RuntimeError(
            "Workflow source did not round-trip through workspace storage"
        )

    workflow = (
        client.post(
            "/api/workflows/register",
            json={"path": path, "function_name": "arm64_compose_smoke"},
        )
        .raise_for_status()
        .json()
    )
    message = "release smoke"
    execution = (
        client.post(
            "/api/workflows/execute",
            json={
                "workflow_id": workflow["id"],
                "input_data": {"message": message},
                "sync": False,
            },
        )
        .raise_for_status()
        .json()
    )

    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        run = (
            client.get(f"/api/executions/{execution['execution_id']}")
            .raise_for_status()
            .json()
        )
        if run["status"] == "Success":
            result = run["result"]
            if result["message"] != message or result["arch"] != "aarch64":
                raise RuntimeError(
                    "Workflow returned unexpected output or architecture"
                )
            if result["host"] not in os.environ["WORKER_HOSTS"].split(","):
                raise RuntimeError("Execution did not run on a Compose worker")
            print(
                "Workspace storage and asynchronous ARM64 worker execution passed",
                flush=True,
            )
            return
        if run["status"] not in ("Pending", "Running"):
            raise RuntimeError(f"Workflow execution ended with status {run['status']}")
        time.sleep(1)
    raise TimeoutError("Workflow execution did not finish")


if __name__ == "__main__":
    with httpx.Client(base_url="http://client", timeout=15, trust_env=False) as client:
        smoke(client)
