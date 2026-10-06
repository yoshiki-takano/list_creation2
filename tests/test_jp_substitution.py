# -*- coding: utf-8 -*-
import pandas as pd
import pytest

from jp_substitution import (
    PRIORITY,
    build_index,
    first_claim,
    parse_pubno,
    read_csv,
    substitute_rows,
    to_status,
)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("JP2020123456A", ("pub", "2020123456")),
        ("jp 2020-123456 a", ("pub", "2020123456")),
        ("JP11123456A", ("pub", "1999123456")),
        ("JP63123456A", ("pub", "1988123456")),
        ("JP6543210B2", ("reg", "6543210")),
        ("JP06543210B2", ("reg", "6543210")),
        ("WO2020123456A1", ("wo", "WO2020123456")),
        ("US1234567B2", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_pubno(value, expected):
    assert parse_pubno(value) == expected


def test_first_claim():
    text = "【請求項１】Ａを備える装置。\n【請求項２】請求項１の装置。"
    assert first_claim(text) == "【請求項１】Ａを備える装置。"
    assert first_claim(" 請求項なし ") == "請求項なし"


@pytest.mark.parametrize(
    "code, expected",
    [("", "有効"), ("Z01", "有効"), ("Ｚ０３", "有効"), ("Z02", "失効"), ("Z04", "失効"), ("X99", "")],
)
def test_to_status(code, expected):
    assert to_status(code) == expected


def _csv_df():
    return pd.DataFrame(
        [
            {
                "国際公開番号": "", "公開／公表番号": "2020123456", "特許／実案登録番号": "",
                "発明（考案）名称": "装置", "出願人": "甲株式会社,乙株式会社", "権利者（審）": "",
                "要約": "", "ステータス情報": "Z02",
            },
            {
                "国際公開番号": "", "公開／公表番号": "", "特許／実案登録番号": "0006543210",
                "発明（考案）名称": "方法", "出願人": "甲株式会社", "権利者（審）": "丙株式会社",
                "要約": "要約B", "ステータス情報": "",
            },
            {
                "国際公開番号": "WO2020999999", "公開／公表番号": "", "特許／実案登録番号": "",
                "発明（考案）名称": "", "出願人": "", "権利者（審）": "",
                "要約": "", "ステータス情報": "",
            },
            {
                "国際公開番号": "WO2020999999", "公開／公表番号": "", "特許／実案登録番号": "",
                "発明（考案）名称": "国際", "出願人": "丁", "権利者（審）": "",
                "要約": "要約W", "ステータス情報": "",
            },
        ]
    )


def test_build_index_priority_and_duplicates():
    index, fields = build_index(_csv_df(), PRIORITY["権利者優先"])
    assert {"title", "applicant", "abstract", "status"} <= fields
    assert "inventor" not in fields
    assert index["pub"]["2020123456"]["applicant"] == "甲株式会社 | 乙株式会社"
    assert index["pub"]["2020123456"]["status"] == "失効"
    assert index["reg"]["6543210"]["applicant"] == "丙株式会社"
    assert index["wo"]["WO2020999999"]["title"] == "国際"

    index2, _ = build_index(_csv_df(), PRIORITY["出願人優先"])
    assert index2["reg"]["6543210"]["applicant"] == "甲株式会社"


def test_build_index_without_source_columns():
    with pytest.raises(ValueError):
        build_index(pd.DataFrame([{"公報番号": "1"}]), PRIORITY["権利者優先"])


def test_substitute_rows():
    index, fields = build_index(_csv_df(), PRIORITY["権利者優先"])
    rows = [
        {"公報番号": "JP2020123456A", "タイトル": "Device", "出願人/権利者": "A", "抄録": "abst", "ステータス": "有効"},
        {"公報番号": "JP6543210B2", "タイトル": "Method", "出願人/権利者": "B", "抄録": "", "ステータス": "有効"},
        {"公報番号": "JP2021000001A", "タイトル": "X", "出願人/権利者": "C", "抄録": "", "ステータス": ""},
        {"公報番号": "US1234567B2", "タイトル": "Y", "出願人/権利者": "D", "抄録": "", "ステータス": ""},
    ]
    result = substitute_rows(rows, index, fields, ["公報番号", "タイトル", "出願人/権利者", "抄録", "発明者"])

    out = result["rows"]
    assert out[0]["タイトル"] == "装置"
    assert out[0]["抄録"] == "abst"  # empty CSV value keeps original
    assert out[0]["ステータス"] == "有効"  # not a selected field
    assert out[1]["出願人/権利者"] == "丙株式会社"
    assert out[1]["抄録"] == "要約B"
    assert out[3] == rows[3]
    assert rows[0]["タイトル"] == "Device"
    assert result["target"] == 3
    assert len(result["changes"]) == 2
    assert result["unmatched"] == [{"公報番号": "JP2021000001A"}]
    assert result["replaced"] == ["タイトル", "出願人/権利者", "抄録"]
    assert result["skipped"] == ["発明者"]


def test_read_csv_encodings():
    text = "公報番号,発明（考案）名称\n1,装置\n"
    assert read_csv(text.encode("cp932")).iloc[0, 1] == "装置"
    assert read_csv(text.encode("utf-8-sig")).iloc[0, 1] == "装置"
