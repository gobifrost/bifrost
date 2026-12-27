"""Keep explicit identity strings out of platform log calls."""

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

_LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "fatal"}
_IDENTITY_FIELDS = {"email", "owner_email", "updated_by", "created_by"}
_EMAIL_LITERAL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")


def _identity_log_lines(source: str) -> Iterator[int]:
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        target = call.func
        if isinstance(target, ast.Attribute):
            if target.attr not in _LOG_METHODS:
                continue
            receiver = target.value
            if not isinstance(receiver, (ast.Name, ast.Attribute)):
                continue
            name = receiver.id if isinstance(receiver, ast.Name) else receiver.attr
            if not (name.lstrip("_") == "log" or name.endswith("logger")):
                continue
        elif not isinstance(target, ast.Name) or target.id != "log_safe_exception":
            continue

        for value in (*call.args, *call.keywords):
            for node in ast.walk(value):
                if isinstance(node, (ast.Name, ast.Attribute)):
                    field = node.id if isinstance(node, ast.Name) else node.attr
                    if field in _IDENTITY_FIELDS or field.endswith("_email"):
                        yield call.lineno
                        break
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if node.value == "email" or _EMAIL_LITERAL.search(node.value):
                        yield call.lineno
                        break


@pytest.mark.parametrize(
    ("source", "rejected"),
    [
        ('logger.info("Signed in %s", user.email)', True),
        ('logger.warning("Write by %s", log_safe(updated_by))', True),
        ('logger.debug("Decoded %s", claims.get("email"))', True),
        ('logger.error("Invalid account person@example.test")', True),
        ('log_safe_exception(logger, f"Sign-in failed for {actor_email}")', True),
        ('logger.info("Signed in", extra={"user_id": user.id})', False),
        ('logger.warning("Token missing required email claim")', False),
    ],
)
def test_platform_log_identity_check(source, rejected):
    assert bool(list(_identity_log_lines(source))) is rejected


def test_platform_logs_do_not_use_email_or_audit_actor_fields():
    api = Path(__file__).resolve().parents[2]
    violations = []
    for root in (api / "src", api / "shared"):
        for path in sorted(root.rglob("*.py")):
            violations.extend(
                f"{path.relative_to(api)}:{line}"
                for line in sorted(set(_identity_log_lines(path.read_text(encoding="utf-8"))))
            )
    assert not violations, "Log user_id or org_id instead of identity text:\n" + "\n".join(violations)
