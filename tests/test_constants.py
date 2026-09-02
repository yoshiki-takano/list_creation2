# -*- coding: utf-8 -*-
import pytest

from constants import (
    DEFAULT_FAMILY_COUNTRIES,
    build_family_output_labels,
    needs_input_priority_marker,
    normalize_family_countries,
    to_output_field,
    ui_label_with_marker,
)


@pytest.mark.parametrize(
    ("display_name", "expected"),
    [
        ("DWPIファミリーメンバー", "DWPIファミリ"),
        ("その他", "OTHER"),
        ("公報番号", "公報番号"),
    ],
)
def test_to_output_field(display_name, expected):
    assert to_output_field(display_name) == expected


def test_normalize_family_countries_uppercases_and_dedupes():
    assert normalize_family_countries([" jp ", "US", "jp", ""]) == ["JP", "US"]


def test_build_family_output_labels_uses_plain_names_for_default():
    labels = build_family_output_labels(DEFAULT_FAMILY_COUNTRIES)
    assert labels["五庁有効ファミリ"] == "五庁有効ファミリ"
    assert labels["五庁失効ファミリ"] == "五庁失効ファミリ"


def test_build_family_output_labels_prefixes_custom_countries():
    labels = build_family_output_labels(["jp", "us"])
    assert labels["五庁有効ファミリ"] == "JP, US有効ファミリ"
    assert labels["五庁失効ファミリ"] == "JP, US失効ファミリ"
    assert labels["その他ファミリ"] == "その他ファミリ"


@pytest.mark.parametrize(
    ("display_name", "expected"),
    [
        ("公報番号", True),
        ("タイトル", True),
        ("DSI index", False),
        ("ランク", False),
    ],
)
def test_needs_input_priority_marker(display_name, expected):
    assert needs_input_priority_marker(display_name) is expected


def test_ui_label_with_marker():
    assert ui_label_with_marker("公報番号") == "公報番号*"
    assert ui_label_with_marker("ランク", "ランク (RANK)") == "ランク (RANK)"
