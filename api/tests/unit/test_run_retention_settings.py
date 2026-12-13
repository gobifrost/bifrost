import pytest
from pydantic import ValidationError

from src.models.contracts.run_retention import RunRetentionSettings, RunRetentionSettingsUpdate


def test_default_is_thirty_days():
    assert RunRetentionSettings().days == 30


@pytest.mark.parametrize("days", [30, 365, 3650, None])
def test_accepts_window_or_forever(days):
    assert RunRetentionSettingsUpdate(days=days).days == days


@pytest.mark.parametrize("days", [0, 29, 3651])
def test_rejects_out_of_range(days):
    with pytest.raises(ValidationError):
        RunRetentionSettingsUpdate(days=days)


def test_update_requires_days_key():
    with pytest.raises(ValidationError):
        RunRetentionSettingsUpdate.model_validate({})


@pytest.mark.parametrize("policy", [
    {"days": 30, "payload_days": 30},
    {"days": 30, "payload_days": 0},
    {"days": 90, "archive_follow_retention": False, "archive_days": 60},
    {"days": None, "archive_follow_retention": False, "archive_days": 60},
    {"days": 30, "archive_days": 60},
])
def test_run_payload_windows_reject_unsafe_or_ambiguous_combinations(policy):
    with pytest.raises(ValidationError):
        RunRetentionSettingsUpdate.model_validate(policy)


def test_archive_is_opt_in_and_can_outlive_rows():
    assert RunRetentionSettings().payload_days is None
    policy = RunRetentionSettingsUpdate(days=30, payload_days=7, archive_follow_retention=False, archive_days=90)
    assert policy.archive_days == 90
