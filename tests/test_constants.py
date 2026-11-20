# -*- coding: utf-8 -*-
import pytest

from constants import (
    DEFAULT_FAMILY_COUNTRIES,
    FAMILY_COUNTRY_OPTIONS,
    build_family_output_labels,
    family_country_options_for_publication_numbers,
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


def test_family_country_options_include_unique_valid_publication_prefixes():
    options = family_country_options_for_publication_numbers(
        ["ZZ123A", "US2020A1", "zz123a", "1JP123", ""]
    )
    assert options[: len(FAMILY_COUNTRY_OPTIONS)] == FAMILY_COUNTRY_OPTIONS
    assert all(country in options for country in DEFAULT_FAMILY_COUNTRIES)
    assert options.count("US") == 1
    assert options[-1] == "ZZ"
    assert "1J" not in options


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
