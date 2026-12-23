"""Portable secret string display masking."""

REDACTED = "[REDACTED]"


class SecretString(str):
    """A string that masks itself in display/logging but preserves its value."""

    def __repr__(self) -> str:
        return f"'{REDACTED}'"

    def __str__(self) -> str:
        return REDACTED

    def __format__(self, format_spec: str) -> str:
        return super().__str__().__format__(format_spec)

    def get_secret_value(self) -> str:
        """Get the actual secret value."""
        return super().__str__()


__all__ = ["REDACTED", "SecretString"]
