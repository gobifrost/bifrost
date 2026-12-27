"""Human-facing labels for shared correspondence."""

import pytest

from src.services.chat_presentation import missing_source_fields, parse_source
from src.services.thread_access import thread_title
from src.models.orm.agent_intake import ChatSourceStyle


def test_missing_fields_preserve_the_saved_label_and_icon():
    style = ChatSourceStyle(label="Original Name", icon="chat")
    fields = missing_source_fields(style)
    assert fields == ["color"]
    assert parse_source('{"color":"teal","label":"Overwrite","icon":"mail"}', fields) == {"color": "teal"}
    style.color = "teal"
    assert not missing_source_fields(style)


@pytest.mark.parametrize("output", [
    '[]', '{"icon":"https://wrong.invalid","color":"blue","label":"X"}',
    '{"icon":"mail","color":"red; background:url(x)","label":"X"}',
    '{"icon":"mail","color":"blue","label":""}', 'not json',
])
def test_provider_output_is_bounded(output):
    with pytest.raises(ValueError):
        parse_source(output, missing_source_fields(None))


def test_title_uses_readable_opening_text():
    assert thread_title("<@123456>  Can you\n take this?") == "Can you take this?"
    assert thread_title("<@!123>") == "Shared Conversation"
    assert thread_title(None) == "Shared Conversation"
    assert thread_title("x" * 100) == "x" * 95 + "…"
