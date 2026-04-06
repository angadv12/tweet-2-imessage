import pytest

from tweet2imessage.config import TARGET_MULTI_GROUP, TARGET_NAMED_GROUP, TARGET_SINGLE
from tweet2imessage.interactive import normalize_csv_handles, validate_target_value


def test_normalize_csv_handles_trims_dedupes_and_drops_empty_values():
    assert normalize_csv_handles(" a@example.com, +1555 , a@example.com, , +1555 ") == [
        "a@example.com",
        "+1555",
    ]


@pytest.mark.parametrize(
    ("target_type", "target_value"),
    [
        (TARGET_SINGLE, ""),
        (TARGET_MULTI_GROUP, ["+1555"]),
        (TARGET_NAMED_GROUP, ""),
    ],
)
def test_validate_target_value_rejects_invalid_shapes(target_type, target_value):
    with pytest.raises(ValueError):
        validate_target_value(target_type, target_value)
