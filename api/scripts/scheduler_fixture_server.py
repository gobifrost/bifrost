"""Local HTTP and Git fixtures for integration tests.

This process deliberately behaves like external OAuth, embeddings, and Git
providers while remaining entirely inside the debug/test Compose network.
"""

from __future__ import annotations

import json
import shutil
import signal
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse


ROOT = Path(tempfile.gettempdir()) / "bifrost-scheduler-fixtures"
WORK_REPO = ROOT / "solution-update-work"
BARE_REPO = ROOT / "solution-update.git"

FIXTURE_OAUTH_CLIENT_ID = "scheduler-fixture-client"
FIXTURE_OAUTH_CLIENT_SECRET = "scheduler-fixture-secret"
FIXTURE_OAUTH_REFRESH_TOKEN = "scheduler-fixture-refresh"
FIXTURE_OAUTH_CODE = "scheduler-fixture-code"
FIXTURE_OAUTH_SCOPE = "fixture.read"
FIXTURE_MCP_ACCESS_TOKEN = "scheduler-fixture-access-service"
FIXTURE_MCP_TOOL_NAME = "scheduler_fixture_echo"


def mcp_tool_catalog() -> list[dict[str, object]]:
    return [
        {
            "name": FIXTURE_MCP_TOOL_NAME,
            "description": "Echoes deterministic scheduler fixture input.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                },
                "required": ["message"],
            },
        }
    ]


def mcp_jsonrpc_response(request: dict[str, object]) -> dict[str, object] | None:
    request_id = request.get("id")
    method = request.get("method")
    if request_id is None:
        return None

    if method == "initialize":
        params = request.get("params")
        protocol_version = "2024-11-05"
        if isinstance(params, dict) and isinstance(params.get("protocolVersion"), str):
            protocol_version = params["protocolVersion"]
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "scheduler-fixture-mcp",
                    "version": "1.0.0",
                },
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"tools": mcp_tool_catalog()},
        }

    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": "Method not found"},
    }


def _run_git(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def prepare_solution_repository() -> None:
    """Create a deterministic remote whose descriptor is newer than the install."""
    shutil.rmtree(ROOT, ignore_errors=True)
    WORK_REPO.mkdir(parents=True)
    (WORK_REPO / "bifrost.solution.yaml").write_text(
        "slug: scheduler-update-fixture\n"
        "name: Scheduler Update Fixture\n"
        "version: 2.0.0\n",
        encoding="utf-8",
    )
    _run_git("init", "--initial-branch=main", cwd=WORK_REPO)
    _run_git("config", "user.email", "scheduler-fixture@gobifrost.local", cwd=WORK_REPO)
    _run_git("config", "user.name", "Bifrost Scheduler Fixture", cwd=WORK_REPO)
    _run_git("add", "bifrost.solution.yaml", cwd=WORK_REPO)
    _run_git("commit", "-m", "Fixture Solution 2.0.0", cwd=WORK_REPO)
    _run_git("clone", "--bare", str(WORK_REPO), str(BARE_REPO))
    (BARE_REPO / "git-daemon-export-ok").touch()


NORTHBANK_SCHEDULING_QUESTION = "Is Northbank ready to schedule?"
SPECIALIST_FOLLOWUP = "Who owns the follow-up?"
SCHEDULING_FINDING = "The customer confirmed Thursday at 10 AM. Nina owns the ticket."
THREAD_TRIGGER_TOOL_REQUEST = "Please confirm this Teams channel message is attached to the right ticket."


ROUTINE_REQUEST = "Every Friday at 3 PM, ask me what went well this week and follow up on my goals."


def _chat_content(request: dict[str, object]) -> str:
    messages = request.get("messages")
    if isinstance(messages, list) and messages:
        instructions = str(messages[0].get("content"))
        if "Choose Chat source metadata" in instructions:
            return json.dumps({"label": "Discord DM", "icon": "discord", "color": "purple"})
        if "Generate a very short" in instructions and "missing field type" in str(messages[-1]):
            return "Document Relationship Fields"
    if request.get("model") == "fixture-knowledge-vision":
        messages = request.get("messages")
        if isinstance(messages, list):
            for message in messages:
                content = message.get("content")
                if isinstance(content, list) and any(
                    part.get("type") == "image_url" for part in content
                ):
                    return "Fixture screenshot shows BitLocker recovery key escrow."
        return "Missing fixture screenshot."
    if request.get("model") == "fixture-addressed-chat":
        messages = request.get("messages")
        if isinstance(messages, list):
            if messages and messages[-1].get("role") == "tool" and ROUTINE_REQUEST in str(messages):
                return "I’ll check in with you on Fridays." if "routine_id" in str(messages[-1]) else "Scheduling failed."
            if messages and "[fixture:verify-addressed-history]" in str(messages[-1].get("content")):
                history = [str(message.get("content")) for message in messages]
                expected = (
                    "Reminder: please reply to ticket INC-42 before the customer callback.",
                    "Unrelated question: where is the nearest coffee shop?",
                    "Ticket INC-42: the customer confirmed Thursday at 10 AM.",
                    "Thanks, I will follow up with the customer now.",
                )
                if all(any(entry in content for content in history) for entry in expected) and not any(
                    "Private ticket INC-42 note: do not send this to the DM." in content
                    for content in history
                ):
                    return "Fixture outbound history verified."
                return "Fixture outbound history missing."
            parts = [str(message.get("content")) for message in messages if message.get("role") == "system"]
            if "Fixture specialist instructions." in " ".join(parts):
                if any(SPECIALIST_FOLLOWUP in str(message.get("content")) for message in messages):
                    return "Nina owns the follow-up."
                return SCHEDULING_FINDING
            if messages and messages[-1].get("role") == "tool":
                if SCHEDULING_FINDING in str(messages[-1].get("content")):
                    return "Yes. Nina can schedule the appointment for Thursday at 10 AM."
            if messages and NORTHBANK_SCHEDULING_QUESTION in str(messages[-1].get("content")):
                return "I could not verify an appointment window."
    if request.get("model") == "fixture-summary":
        return json.dumps(
            {
                "asked": "Run the fixture chat agent.",
                "did": "Called the fixture chat model.",
                "answered": "ok",
                "confidence": 0.9,
                "metadata": {"fixture": "summary"},
            }
        )
    return "ok"


def chat_completion_payload(request: dict[str, object]) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": "chatcmpl-fixture",
        "object": "chat.completion",
        "created": 0,
        "model": request.get("model", "fixture-chat"),
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": _chat_content(request)},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "total_tokens": 2,
        },
    }
    if request.get("model") == "fixture-missing-usage":
        del payload["usage"]
    if request.get("model") == "fixture-addressed-chat":
        tool_call = _chat_tool_call(request)
        if tool_call is not None:
            payload["choices"] = [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{key: value for key, value in tool_call.items() if key != "index"}],
                },
                "finish_reason": "tool_calls",
            }]
    return payload


def _chat_tool_call(request: dict[str, object]) -> dict[str, object] | None:
    messages = request.get("messages")
    tools = request.get("tools")
    if not isinstance(messages, list) or not messages or not isinstance(tools, list):
        return None
    latest = messages[-1]
    functions = {entry["function"]["name"]: entry["function"] for entry in tools}
    if latest.get("role") != "user":
        return None
    content = str(latest.get("content"))
    if "[fixture:ask]" in content and "request_conversation_input" in functions:
        name = "request_conversation_input"
        arguments = {"question": "What is the synthetic confirmation code?"}
    elif "[fixture:knowledge]" in content and "create_knowledge" in functions:
        name = "create_knowledge"
        arguments = {
            "namespace": "fixture-ticketing-standards",
            "content": "Check the backup before replacing a disk.",
            "source": "fixture-ticket-42",
            "key": "disk-replacement",
        }
    elif "[fixture:remember]" in content and "save_personal_memory" in functions:
        name = "save_personal_memory"
        arguments = {"content": "My briefing starts with open appointments."}
    elif ROUTINE_REQUEST in content and "schedule_routine" in functions:
        name = "schedule_routine"
        arguments = {
            "name": "Friday Reflection", "cadence": "friday", "local_time": "15:00",
            "instructions": "Ask me what went well this week and follow up on my goals.",
        }
    elif "[fixture:routine]" in content:
        matches = [name for name in functions if name.startswith("wf_routine_probe_")]
        if len(matches) != 1:
            return None
        name = matches[0]
        arguments = {}
    elif THREAD_TRIGGER_TOOL_REQUEST in content:
        # The parent receives ordinary sender text and delegates it. The child
        # receives that same text in its task and invokes its one exact bound
        # workflow tool. Neither turn needs synthetic prompt metadata.
        delegated = [name for name in functions if name.startswith("delegate_to_")]
        workflow = next(
            (name for name in functions if name.startswith("wf_thread_trigger_tool_")),
            None,
        )
        if workflow is not None:
            name = workflow
            arguments = {}
        elif len(delegated) == 1:
            name = delegated[0]
            arguments = {"task": content}
        else:
            return None
    elif NORTHBANK_SCHEDULING_QUESTION in content and "delegate_to_specialist" in functions:
        name = "delegate_to_specialist"
        description = functions[name]["description"]
        specialist = next((line for line in description.splitlines() if ": Scheduling Specialist" in line), None)
        if specialist is None:
            return None
        arguments = {"agent_id": specialist.split(":", 1)[0], "task": "Check the ticket for a confirmed appointment time and owner."}
    else:
        return None
    return {
        "index": 0,
        "id": "call_fixture_chat",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def chat_completion_stream_events(
    request: dict[str, object],
) -> list[dict[str, object] | str]:
    model = request.get("model", "fixture-chat")
    events: list[dict[str, object] | str] = [
        {
            "id": "chatcmpl-fixture",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": ""},
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-fixture",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": _chat_content(request)},
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-fixture",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "total_tokens": 2,
            },
        },
        "[DONE]",
    ]
    if model == "fixture-addressed-chat":
        tool_call = _chat_tool_call(request)
        if tool_call is not None:
            content_event = events[1]
            finish_event = events[2]
            assert isinstance(content_event, dict) and isinstance(finish_event, dict)
            content_event["choices"] = [{
                "index": 0, "delta": {"tool_calls": [tool_call]}, "finish_reason": None,
            }]
            finish_event["choices"] = [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]
    if model == "fixture-missing-usage":
        for event in events:
            if isinstance(event, dict):
                event.pop("usage", None)
    return events


def encode_sse_events(events: list[dict[str, object] | str]) -> bytes:
    lines = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        lines.append(f"data: {data}\n\n")
    return "".join(lines).encode()


class FixtureHandler(BaseHTTPRequestHandler):
    server_version = "BifrostSchedulerFixture/1.0"
    oauth_public_keys: dict[str, str] = {}

    def _json(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        if "\r" in location or "\n" in location:
            self._json(400, {"error": "invalid_request"})
            return
        self.send_response(302)
        self.send_header("Location", location.replace("\r", "%0D").replace("\n", "%0A"))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _empty(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._json(200, {"status": "ok"})
            return

        if parsed.path == "/oauth/authorize":
            query = parse_qs(parsed.query)
            redirect_uri = query.get("redirect_uri", [""])[0]
            state = query.get("state", [""])[0]
            client_id = query.get("client_id", [""])[0]
            response_type = query.get("response_type", [""])[0]
            code_challenge = query.get("code_challenge", [""])[0]
            code_challenge_method = query.get("code_challenge_method", [""])[0]
            if (
                client_id != FIXTURE_OAUTH_CLIENT_ID
                or response_type != "code"
                or not state
                or not (
                    redirect_uri == "http://client:80/oauth/callback"
                    or (redirect_uri.endswith("/api/mcp/oauth/callback")
                        and code_challenge and code_challenge_method == "S256")
                )
            ):
                self._json(400, {"error": "invalid_request"})
                return
            self._redirect(
                redirect_uri
                + "?"
                + urlencode({"code": FIXTURE_OAUTH_CODE, "state": state})
            )
            return

        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)

        if self.path == "/oauth/public-keys":
            registration = json.loads(body)
            public_key = registration["public_key"]
            if not public_key.startswith("-----BEGIN PUBLIC KEY-----"):
                self._json(400, {"error": "expected_public_key"})
                return
            self.oauth_public_keys[registration["client_id"]] = public_key
            self._json(201, {})
            return

        if self.path == "/providers/cohere/v2/embed":
            request = json.loads(body or b"{}")
            input_type = request.get("input_type")
            expected = {"Find my fixture": "search_query", "Thin runner reindex fixture": "search_document"}
            if input_type not in {"search_document", "search_query"} or any(
                expected.get(value, input_type) != input_type for value in request["texts"]
            ):
                self._json(400, {"error": "missing embedding purpose"})
                return
            self._json(200, {
                "embeddings": {"float": [[1.0] + [0.0] * 2047 for _ in request["texts"]]}
            })
            return

        if self.path == "/v1/embeddings":
            request = json.loads(body or b"{}")
            raw_input = request.get("input", [])
            inputs = raw_input if isinstance(raw_input, list) else [raw_input]
            self._json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "object": "embedding",
                            "index": index,
                            # Match OpenAI's default embedding dimension so this
                            # deterministic fixture does not force an unrelated
                            # global reindex when earlier tests created real
                            # text-embedding-3-small rows.
                            "embedding": [1.0] + [0.0] * 1535,
                        }
                        for index, _text in enumerate(inputs)
                    ],
                    "model": request.get("model", "fixture-embedding"),
                    "usage": {
                        "prompt_tokens": len(inputs),
                        "total_tokens": len(inputs),
                    },
                },
            )
            return

        if self.path == "/v1/chat/completions":
            request = json.loads(body or b"{}")
            if request.get("stream") is True:
                body_bytes = encode_sse_events(chat_completion_stream_events(request))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("Content-Length", str(len(body_bytes)))
                self.end_headers()
                self.wfile.write(body_bytes)
                return
            self._json(200, chat_completion_payload(request))
            return

        if self.path == "/mcp":
            authorization = self.headers.get("Authorization", "")
            if authorization != f"Bearer {FIXTURE_MCP_ACCESS_TOKEN}":
                self._json(401, {"error": "unauthorized"})
                return
            try:
                request_payload = json.loads(body or b"{}")
            except json.JSONDecodeError:
                self._json(400, {"error": "invalid_json"})
                return

            if isinstance(request_payload, list):
                responses = [
                    response
                    for item in request_payload
                    if isinstance(item, dict)
                    for response in [mcp_jsonrpc_response(item)]
                    if response is not None
                ]
                if responses:
                    self._json(200, responses)
                else:
                    self._empty(202)
                return

            if not isinstance(request_payload, dict):
                self._json(400, {"error": "invalid_jsonrpc"})
                return
            response = mcp_jsonrpc_response(request_payload)
            if response is None:
                self._empty(202)
                return
            self._json(200, response)
            return

        if self.path != "/oauth/token":
            self._json(404, {"error": "not_found"})
            return
        form = parse_qs(body.decode())
        grant_type = form.get("grant_type", [""])[0]
        if grant_type == "refresh_token":
            expected = {
                "grant_type": "refresh_token",
                "refresh_token": FIXTURE_OAUTH_REFRESH_TOKEN,
                "client_id": FIXTURE_OAUTH_CLIENT_ID,
                "client_secret": FIXTURE_OAUTH_CLIENT_SECRET,
            }
            if any(form.get(key) != [value] for key, value in expected.items()):
                self._json(
                    400,
                    {
                        "error": "invalid_grant",
                        "error_description": "Unexpected scheduler fixture credentials",
                    },
                )
                return
            self._json(
                200,
                {
                    "access_token": "scheduler-fixture-access-refreshed",
                    "refresh_token": FIXTURE_OAUTH_REFRESH_TOKEN,
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": FIXTURE_OAUTH_SCOPE,
                },
            )
            return

        if grant_type == "client_credentials":
            expected = {
                "grant_type": "client_credentials",
                "client_id": FIXTURE_OAUTH_CLIENT_ID,
                "client_secret": FIXTURE_OAUTH_CLIENT_SECRET,
                "scope": FIXTURE_OAUTH_SCOPE,
            }
            if any(form.get(key) != [value] for key, value in expected.items()):
                self._json(
                    400,
                    {
                        "error": "invalid_client",
                        "error_description": "Unexpected scheduler fixture client credentials",
                    },
                )
                return
            self._json(
                200,
                {
                    "access_token": FIXTURE_MCP_ACCESS_TOKEN,
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": FIXTURE_OAUTH_SCOPE,
                },
            )
            return

        if grant_type == "authorization_code":
            expected = {
                "grant_type": "authorization_code",
                "code": FIXTURE_OAUTH_CODE,
                "client_id": FIXTURE_OAUTH_CLIENT_ID,
                "client_secret": FIXTURE_OAUTH_CLIENT_SECRET,
            }
            redirect_uri = form.get("redirect_uri", [""])[0]
            code_verifier = form.get("code_verifier", [""])[0]
            if (
                any(form.get(key) != [value] for key, value in expected.items())
                or not (
                    redirect_uri == "http://client:80/oauth/callback"
                    or (redirect_uri.endswith("/api/mcp/oauth/callback")
                        and len(code_verifier) >= 32)
                )
            ):
                self._json(
                    400,
                    {
                        "error": "invalid_grant",
                        "error_description": "Unexpected scheduler fixture authorization code request",
                    },
                )
                return
            self._json(
                200,
                {
                    "access_token": "scheduler-fixture-access-authorized",
                    "refresh_token": FIXTURE_OAUTH_REFRESH_TOKEN,
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": FIXTURE_OAUTH_SCOPE,
                },
            )
            return

        self._json(
            400,
            {
                "error": "unsupported_grant_type",
                "error_description": "Unsupported scheduler fixture OAuth grant",
            },
        )

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    prepare_solution_repository()
    git_daemon = subprocess.Popen(
        [
            "git",
            "daemon",
            "--reuseaddr",
            "--export-all",
            f"--base-path={ROOT}",
            "--listen=0.0.0.0",
            "--port=9418",
            str(ROOT),
        ]
    )
    server = ThreadingHTTPServer(("0.0.0.0", 8080), FixtureHandler)

    def stop(*_: object) -> None:
        raise SystemExit

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        # Signals and Ctrl+C are the expected clean shutdown paths.
        pass
    finally:
        git_daemon.terminate()
        git_daemon.wait(timeout=5)


if __name__ == "__main__":
    main()
