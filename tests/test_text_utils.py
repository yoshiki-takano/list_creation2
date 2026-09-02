# -*- coding: utf-8 -*-
import pandas as pd
import pytest

from text_utils import (
    extract_dwpi_assignee_codes,
    extract_publication_numbers,
    format_title_by_priority,
    guid_last8_to_date,
    is_kr_registered,
    is_nonempty_text,
    norm_col_name,
    normalize_pubnum_key,
    split_pipe_values,
    to_text_keep_zero,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  publication_number ", "PUBLICATIONNUMBER"),
        ("PUBLICATION NUMBER", "PUBLICATIONNUMBER"),
        ("公報番号", "公報番号"),
    ],
)
def test_norm_col_name(value, expected):
    assert norm_col_name(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        (0, "0"),
        ("  x  ", "x"),
        ("", ""),
    ],
)
def test_to_text_keep_zero(value, expected):
    assert to_text_keep_zero(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        ("", False),
        ("   ", False),
        ("a", True),
        ([], False),
        (["", "  "], False),
        (["", "a"], True),
        (0, True),
    ],
)
def test_is_nonempty_text(value, expected):
    assert is_nonempty_text(value) is expected


def test_normalize_pubnum_key():
    assert normalize_pubnum_key(" jp2005-135453 a. ") == "JP2005135453A"
    assert normalize_pubnum_key(None) == ""


def test_split_pipe_values():
    assert split_pipe_values("A | B|| C ") == ["A", "B", "C"]
    assert split_pipe_values("") == []


@pytest.mark.parametrize(
    ("pub", "expected"),
    [
        ("KR102012345B1", True),
        ("KR1020120012345A", False),
        ("JP2005135453B2", False),
        ("", False),
    ],
)
def test_is_kr_registered(pub, expected):
    assert is_kr_registered(pub) is expected


@pytest.mark.parametrize(
    ("guid", "expected"),
    [
        ("KR-102012345-B1-20240115", "2024-01-15"),
        ("1234", ""),
        ("XX-20241332", ""),          # 月13は不正
        ("XX-18000101", ""),          # 年が範囲外
    ],
)
def test_guid_last8_to_date(guid, expected):
    assert guid_last8_to_date(guid) == expected


def test_format_title_by_priority_prefers_titles_text():
    titles = {"orig": {"en": "Orig title"}}
    assert format_title_by_priority(titles, "Text title") == "Text title"


def test_format_title_by_priority_falls_back_in_order():
    titles = {"mat": {"en": "Mat title"}, "orig": {"en": "Orig title"}}
    assert format_title_by_priority(titles, None) == "Orig title"


def test_format_title_by_priority_returns_empty_when_no_candidate():
    assert format_title_by_priority(None, None) == ""


def test_extract_dwpi_assignee_codes_dedupes_and_keeps_order():
    value = [
        {"CODE": "AAAA", "NAME": "A Corp"},
        {"CODE": "BBBB"},
        {"CODE": "AAAA"},
        {"NAME": "no code"},
    ]
    assert extract_dwpi_assignee_codes(value) == ["AAAA", "BBBB"]


def test_extract_publication_numbers_splits_and_normalizes():
    series = pd.Series(["JP2005135453A. ; us1234", "JP2005135453A", "12345", None])
    valid, invalid = extract_publication_numbers(series)
    assert valid == ["JP2005135453A", "US1234"]
    assert invalid == ["12345"]
