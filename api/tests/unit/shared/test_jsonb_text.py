import pytest

from shared.jsonb_text import UnstorableJsonText, validate_jsonb_text


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ({"a": ["\x00"]}, "NUL character"),
        ({"a": [{"\ud800": 1}]}, "unpaired Unicode surrogate"),
        ({"a": ["\ud83d\ude00\udc00"]}, "unpaired Unicode surrogate"),
    ],
)
def test_jsonb_text_rejects_unstorable_keys_and_values(payload, reason):
    with pytest.raises(UnstorableJsonText, match=reason):
        validate_jsonb_text(payload, subject="Test input")


def test_jsonb_text_accepts_literal_escapes_and_supplementary_characters():
    validate_jsonb_text(
        {r"\u0000": [r"\ud800", "😀", "\ud83d\ude00"]},
        subject="Test input",
    )
