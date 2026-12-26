"""Small, dependency-free authenticated wire protocol for remote launchers.

The launcher uses this module before application imports are permitted.  A
WebSocket gives framing only; every control message is fenced by a persisted
session generation and authenticated hello.  This avoids treating a transport
connection as worker identity.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from base64 import b64decode, b64encode
from dataclasses import asdict, dataclass, field, fields as dataclass_fields, is_dataclass
from collections.abc import Iterator
from typing import Any, Mapping
from uuid import UUID

from src.core.workflow_result import SerializationError


AUTH_DOMAIN = b"bifrost.remote-control.hello.v1\0"
# The WebSocket transports bounded frames. Logical workflow contexts/results
# are fragmented so this transport limit is never an execution payload limit.
MAX_FRAME_BYTES = 1 << 20
# Reassembly spills after one transport frame. Logical execution contexts and
# results keep the same size contract as the local process pipe; the wire
# bound limits only an individual WebSocket frame, never the logical payload.
FRAGMENT_SPOOL_BYTES = MAX_FRAME_BYTES
MAX_CLOCK_SKEW_SECONDS = 60


# The runtime credential protocol this build's children speak, reported in a
# launcher's hello: 2 accepts claims access tokens with run refresh tokens and
# refreshes them on the API's challenge. A hello without the field is 1, which
# receives legacy runtime tokens.
CREDENTIAL_PROTOCOL = 2
# Private WebSocket close code for a matching static launcher whose runs
# have already been finalized by heartbeat-loss recovery.
STATIC_INCARNATION_LOST_CLOSE = 4001

# Exact handler versions a physical launcher can execute. Older launchers
# advertised no list and implemented only workflow and agent-run commands.
LEGACY_EXECUTION_HANDLERS = (("workflow.execute", 1), ("agent.run", 1))
ADDRESSED_AGENT_RUN_HANDLER = ("agent.run", 2)
SCHEDULED_AGENT_RUN_HANDLER = ("agent.run", 3)
EXECUTION_HANDLERS = (
    *LEGACY_EXECUTION_HANDLERS,
    # Version 2 is lane-aware. Fast Path dispatches use it so an executor
    # running a pre-lane build (which only advertises version 1) can never
    # claim reserved work during a rolling upgrade.
    ("workflow.execute", 2),
    # An addressed dispatch needs transcript admission and sequence gating.
    # Older executors can continue claiming the existing agent.run format.
    ADDRESSED_AGENT_RUN_HANDLER,
    # A scheduled turn must check owner, routine revision and organization policy.
    SCHEDULED_AGENT_RUN_HANDLER,
    ("agent.summarize", 1),
    ("agent.summarize_backfill", 1),
)
SUMMARY_CLAIM_PROTOCOL = 1
# Shared execution and capacity policy: live summaries never wait behind a
# backfill, and adding physical workers adds one slot for each handler.
HANDLER_CONCURRENCY_LIMITS = (("agent.summarize", 1), ("agent.summarize_backfill", 1))


def worker_drain_grace_seconds() -> int:
    """Physical stops only. Planned rotation has no additional deadline."""
    seconds = int(os.environ.get("BIFROST_WORKER_DRAIN_GRACE_SECONDS", "300"))
    if seconds < 1:
        raise ValueError("BIFROST_WORKER_DRAIN_GRACE_SECONDS must be positive")
    return seconds


WORKER_DRAIN_GRACE_SECONDS = worker_drain_grace_seconds()


def hello_execution_handlers(frame: Mapping[str, Any]) -> tuple[tuple[str, int], ...]:
    """Intersect advertised capabilities with this API's supported versions."""
    if "handlers" not in frame:
        return LEGACY_EXECUTION_HANDLERS
    advertised = frame["handlers"]
    if not isinstance(advertised, list) or len(advertised) > 64:
        raise ProtocolError("launcher handlers must be a bounded list")
    pairs: list[tuple[str, int]] = []
    for pair in advertised:
        if (
            not isinstance(pair, list) or len(pair) != 2
            or not isinstance(pair[0], str) or isinstance(pair[1], bool)
            or not isinstance(pair[1], int)
        ):
            raise ProtocolError("invalid launcher handler version")
        value = (pair[0], pair[1])
        if value in pairs:
            raise ProtocolError("duplicate launcher handler")
        pairs.append(value)
    summary_protocol = frame.get("summary_claim_protocol", 0)
    if isinstance(summary_protocol, bool) or not isinstance(summary_protocol, int) or summary_protocol < 0:
        raise ProtocolError("invalid summary claim protocol")
    return tuple(
        pair for pair in EXECUTION_HANDLERS if pair in pairs
        and (
            pair in LEGACY_EXECUTION_HANDLERS
            or pair in {("workflow.execute", 2), ADDRESSED_AGENT_RUN_HANDLER, SCHEDULED_AGENT_RUN_HANDLER}
            or summary_protocol == SUMMARY_CLAIM_PROTOCOL
        )
    )


def hello_credential_protocol(frame: Mapping[str, Any]) -> int:
    """The credential protocol a launcher's hello frame reports (1 when absent)."""
    value = frame.get("credential_protocol")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 1
    return value


class CredentialRouteChanged(Exception):
    """A dispatch's credentials were minted for a launcher session that has
    since been replaced; they are never sent to the new session."""


class ProtocolError(ValueError):
    """A peer supplied an invalid or unsafe control frame."""


class PayloadSerializationError(ProtocolError):
    """A local control payload cannot be represented by the JSON wire contract."""


class AuthenticationError(ProtocolError):
    """A peer did not prove possession of the platform control secret."""


@dataclass(frozen=True)
class Hello:
    launcher_id: UUID
    incarnation_id: UUID
    job_uid: str | None
    pod_uid: str | None
    hostname: str
    form: str
    issued_at: int
    nonce: str
    hello_sequence: int
    resource_uid: str | None = field(default=None, kw_only=True)
    execution_lane: str = field(default="normal", kw_only=True)

    def __post_init__(self) -> None:
        if not self.hostname or self.form not in {"job", "static", "external"}:
            raise ProtocolError("hello identity fields are required")
        if self.form == "job" and (not self.job_uid or not self.pod_uid):
            raise ProtocolError("job hello requires Kubernetes identities")
        if self.form != "job" and (self.job_uid is not None or self.pod_uid is not None):
            raise ProtocolError("non-Kubernetes hello cannot claim Kubernetes identities")
        if self.form == "external":
            if self.resource_uid is None or re.fullmatch(r"[a-zA-Z0-9._:-]{1,255}", self.resource_uid) is None:
                raise ProtocolError("external hello requires a capacity resource identity")
        elif self.resource_uid is not None:
            raise ProtocolError("only external workers may claim a capacity resource identity")
        if len(self.nonce) < 24 or len(self.nonce) > 256:
            raise ProtocolError("hello nonce must be 24-256 characters")
        if self.hello_sequence < 1:
            raise ProtocolError("hello sequence must be positive")
        if self.execution_lane not in {"normal", "fast_path"}:
            raise ProtocolError("hello execution lane is invalid")

    def canonical_bytes(self) -> bytes:
        fields = {
            "incarnation_id": str(self.incarnation_id),
            "issued_at": self.issued_at,
            "form": self.form,
            "job_uid": self.job_uid,
            "launcher_id": str(self.launcher_id),
            "nonce": self.nonce,
            "pod_uid": self.pod_uid,
            "hostname": self.hostname,
            "hello_sequence": self.hello_sequence,
        }
        # Existing Normal launchers signed this exact shape. Fast Path is the
        # opt-in capability, so only it extends the signed identity.
        if self.execution_lane != "normal":
            fields["execution_lane"] = self.execution_lane
        if self.form == "external":
            fields["resource_uid"] = self.resource_uid
        return json.dumps(
            fields,
            separators=(",", ":"),
            sort_keys=True,
        ).encode()


@dataclass(frozen=True)
class SignedHello(Hello):
    proof: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SignedHello":
        try:
            return cls(
                launcher_id=UUID(str(value["launcher_id"])),
                incarnation_id=UUID(str(value["incarnation_id"])),
                job_uid=str(value["job_uid"]) if value.get("job_uid") is not None else None,
                pod_uid=str(value["pod_uid"]) if value.get("pod_uid") is not None else None,
                hostname=str(value["hostname"]),
                form=str(value["form"]),
                issued_at=int(value["issued_at"]),
                nonce=str(value["nonce"]),
                hello_sequence=int(value["hello_sequence"]),
                resource_uid=str(value["resource_uid"]) if value.get("resource_uid") is not None else None,
                execution_lane=str(value.get("execution_lane", "normal")),
                proof=str(value["proof"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AuthenticationError("invalid hello") from exc

    def to_dict(self) -> dict[str, Any]:
        fields = asdict(self)
        if self.form != "external":
            fields.pop("resource_uid")
        return {key: str(value) if isinstance(value, UUID) else value for key, value in fields.items()}


def _plain(value: Any) -> Any:
    """A value JSON has no form for: a dataclass by its fields, the rest as text."""
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: getattr(value, item.name) for item in dataclass_fields(value)}
    return str(value)


@dataclass(frozen=True)
class ControlEnvelope:
    session_generation: int
    sequence: int
    kind: str
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        if self.session_generation < 1 or self.sequence < 1:
            raise ProtocolError("session generation and sequence must be positive")
        if not self.kind or len(self.kind) > 64:
            raise ProtocolError("invalid control message kind")

    def _encode(self) -> str:
        # Payloads follow execution-result JSON semantics, including mixed keys.
        # Deterministic sorting is required only for signed Hello bytes.
        fields = {
            "session_generation": self.session_generation,
            "sequence": self.sequence,
            "kind": self.kind,
            "payload": self.payload,
        }
        completion = self.payload.get("result")
        has_workflow_output = (
            self.kind == "event" and self.payload.get("event") == "result"
            and isinstance(completion, dict) and completion.get("success") is True
            and "service" not in completion and "result" in completion
        )
        try:
            if not has_workflow_output:
                return json.dumps(fields, default=_plain, separators=(",", ":"))

            # The API cannot detect non-finite keys once the wire encoder
            # turns them into strings. Encode the output strictly and place it
            # at the end of the completion, after permissively encoded metadata.
            metadata = {key: value for key, value in completion.items() if key != "result"}
            payload = {key: value for key, value in self.payload.items() if key != "result"}
            output = json.dumps(
                completion["result"], default=_plain, separators=(",", ":"), allow_nan=False,
            )
            fields["payload"] = {**payload, "result": metadata}
            encoded = json.dumps(fields, default=_plain, separators=(",", ":"))
            # The final three braces close the completion, payload, and envelope.
            return f'{encoded[:-3]},"result":{output}' + "}}}"
        except Exception as exc:
            # Values may implement arbitrary __str__ hooks. Never echo their
            # exception text (which can contain secrets) onto the wire.
            message = (
                str(SerializationError.from_json_error(exc))
                if has_workflow_output else "Control payload could not be serialized"
            )
            raise PayloadSerializationError(message) from None

    def to_json(self) -> str:
        raw = self._encode()
        if len(raw.encode()) > MAX_FRAME_BYTES:
            raise ProtocolError("control frame exceeds limit")
        return raw

    @classmethod
    def from_json(cls, raw: str | bytes) -> "ControlEnvelope":
        return cls._parse_json(raw, max_bytes=MAX_FRAME_BYTES)

    @classmethod
    def _parse_json(cls, raw: str | bytes, *, max_bytes: int) -> "ControlEnvelope":
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if not isinstance(raw, str) or len(raw.encode()) > max_bytes:
            raise ProtocolError("control frame exceeds limit")
        try:
            value = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ProtocolError("control frame is not JSON") from exc
        return cls._from_value(value)

    @classmethod
    def _from_value(cls, value: Any) -> "ControlEnvelope":
        if not isinstance(value, dict):
            raise ProtocolError("control frame must be a JSON object")
        try:
            payload = value["payload"]
            if not isinstance(payload, dict):
                raise TypeError("payload")
            return cls(
                session_generation=int(value["session_generation"]),
                sequence=int(value["sequence"]),
                kind=str(value["kind"]),
                payload=payload,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError("invalid control envelope") from exc


def frames(envelope: ControlEnvelope) -> Iterator[str]:
    """Encode one logical envelope, once, into bounded ordered wire frames."""
    text = envelope._encode()
    raw = text.encode()
    # A base64 fragment plus JSON envelope must fit in MAX_FRAME_BYTES.
    chunk_size = ((MAX_FRAME_BYTES - 1024) * 3) // 4
    if len(raw) <= chunk_size:
        yield text
        return
    message_id = secrets.token_urlsafe(18)
    total = (len(raw) + chunk_size - 1) // chunk_size
    for index, offset in enumerate(range(0, len(raw), chunk_size)):
        yield ControlEnvelope(
            session_generation=envelope.session_generation,
            sequence=envelope.sequence + index,
            kind="fragment",
            payload={
                "message_id": message_id,
                "index": index,
                "total": total,
                "data": b64encode(raw[offset : offset + chunk_size]).decode(),
            },
        ).to_json()


class FragmentAssembler:
    """One bounded, ordered message buffer per control connection."""

    def __init__(self) -> None:
        self._message_id: str | None = None
        self._total = 0
        self._count = 0
        self._spool: Any = None

    def feed(self, envelope: ControlEnvelope) -> ControlEnvelope | None:
        if envelope.kind != "fragment":
            if self._message_id is not None:
                raise ProtocolError("interleaved control message fragments")
            return envelope
        payload = envelope.payload
        try:
            message_id = str(payload["message_id"])
            index = int(payload["index"])
            total = int(payload["total"])
            data = b64decode(str(payload["data"]), validate=True)
        except (KeyError, TypeError, ValueError) as exc:
            self._reset()
            raise ProtocolError("invalid control fragment") from exc
        if total < 2 or total > 2**31 or index < 0 or index >= total:
            self._reset()
            raise ProtocolError("invalid control fragment sequence")
        if self._message_id is None:
            if index != 0:
                raise ProtocolError("fragment sequence must start at zero")
            self._message_id, self._total = message_id, total
            self._spool = tempfile.SpooledTemporaryFile(max_size=FRAGMENT_SPOOL_BYTES, mode="w+b")
        if message_id != self._message_id or total != self._total or index != self._count:
            self._reset()
            raise ProtocolError("out-of-order control fragments")
        assert self._spool is not None
        self._spool.write(data)
        self._count += 1
        if self._count != total:
            return None
        self._spool.seek(0)
        try:
            return ControlEnvelope._from_value(json.load(self._spool))
        except (TypeError, ValueError) as exc:
            raise ProtocolError("reassembled control message is not JSON") from exc
        finally:
            self._reset()

    def _reset(self) -> None:
        self._message_id = None
        self._total = 0
        self._count = 0
        if self._spool is not None:
            self._spool.close()
        self._spool = None


def new_nonce() -> str:
    return secrets.token_urlsafe(32)


def nonce_digest(nonce: str) -> str:
    """Persist only a one-way replay marker, never a bearer credential."""
    return hashlib.sha256(nonce.encode()).hexdigest()


def sign_hello(secret: str, hello: Hello) -> SignedHello:
    proof = hmac.new(secret.encode(), AUTH_DOMAIN + hello.canonical_bytes(), hashlib.sha256).hexdigest()
    return SignedHello(**asdict(hello), proof=proof)


def verify_hello(
    secret: str,
    hello: SignedHello,
    *,
    now: int | None = None,
    max_clock_skew_seconds: int = MAX_CLOCK_SKEW_SECONDS,
) -> Hello:
    if now is None:
        now = int(time.time())
    if abs(now - hello.issued_at) > max_clock_skew_seconds:
        raise AuthenticationError("hello proof expired")
    unsigned = Hello(
        launcher_id=hello.launcher_id,
        incarnation_id=hello.incarnation_id,
        job_uid=hello.job_uid,
        pod_uid=hello.pod_uid,
        hostname=hello.hostname,
        form=hello.form,
        issued_at=hello.issued_at,
        nonce=hello.nonce,
        hello_sequence=hello.hello_sequence,
        resource_uid=hello.resource_uid,
        execution_lane=hello.execution_lane,
    )
    expected = sign_hello(secret, unsigned).proof
    if not hmac.compare_digest(hello.proof, expected):
        raise AuthenticationError("invalid hello proof")
    return unsigned

