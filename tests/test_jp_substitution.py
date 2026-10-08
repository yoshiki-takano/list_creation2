# -*- coding: utf-8 -*-
import pandas as pd
import pytest

from jp_substitution import (
    PRIORITY,
    build_index,
    build_jpnet_number_text,
    first_claim,
    parse_pubno,
    read_csv,
    substitute_rows,
    to_jpnet_number,
    to_status,
)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("JP2020123456A", "A  2020-123456"),
        ("JP2020512345A", "T  2020-512345"),
        ("JP9092932A", "A  H09-092932"),
        ("JP09092932A", "A  H09-092932"),
        ("JP11123456A", "A  H11-123456"),
        ("JP63123456A", "A  S63-123456"),
        ("JP8500001A", "T  H08-500001"),
        ("JP6543210B2", "B9 6543210"),
        ("JP06543210B2", "B9 6543210"),
        ("JP3212345U", "U  3212345"),
        ("jp 2020-123456 a", "A  2020-123456"),
        ("WO2021012345A1", "WO2021012345A1"),
        ("WO2021/012345", "WO2021012345"),
        ("US1234567B2", None),
        ("", None),
        (None, None),
    ],
)
def test_to_jpnet_number(value, expected):
    assert to_jpnet_number(value) == expected


def test_build_jpnet_number_text():
    rows = [
        {"公報番号": "JP2020123456A"},
        {"公報番号": "US1234567B2"},
        {"公報番号": "WO2021012345A1"},
        {"公報番号": "JP2020123456A"},
    ]
    data, count = build_jpnet_number_text(rows)
    assert count == 2
    assert data.decode("utf-8-sig") == "A  2020-123456\nWO2021012345A1\n"
    dps, _ = build_jpnet_number_text(rows, convert=False)
    assert dps.decode("utf-8-sig") == "JP2020123456A\nWO2021012345A1\n"
    assert build_jpnet_number_text([{"公報番号": "US1B2"}]) == (b"\xef\xbb\xbf", 0)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("JP2020123456A", ("pub", "2020123456")),
        ("jp 2020-123456 a", ("pub", "2020123456")),
        ("JP11123456A", ("pub", "1999123456")),
        ("JP63123456A", ("pub", "1988123456")),
        ("JP6543210B2", ("reg", "6543210")),
        ("JP06543210B2", ("reg", "6543210")),
        ("JP1995111600B2", ("kokoku", "1995111600")),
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


def _row(kind, doc, title, extra=None):
    base = {
        "公報種別": kind, "公報番号": doc, "国際公開番号": "", "公開／公表番号": "", "特許／実案登録番号": "",
        "発明（考案）名称": title, "出願人": "", "出願人 （審）": "", "権利者（審）": "", "要約": "", "ステータス情報": "",
    }
    base.update(extra or {})
    return base


def _csv_df():
    return pd.DataFrame(
        [
            _row("A", "2020123456", "装置", {"公開／公表番号": "2020123456", "特許／実案登録番号": "6543210",
                                             "出願人": "甲株式会社,乙株式会社", "ステータス情報": "Z02"}),
            _row("B9", "6543210", "方法", {"公開／公表番号": "2020123456", "特許／実案登録番号": "6543210",
                                          "出願人": "甲株式会社", "権利者（審）": "丙株式会社", "要約": "要約B"}),
            # 公告(B) row shares 公開番号 with the A row below
            _row("B", "1995111600", "トナ−補給機構", {"公開／公表番号": "1988186278"}),
            _row("A", "1988186278", "トナー補給機構", {"公開／公表番号": "1988186278"}),
            _row("T", "2022508415", "公表", {"公開／公表番号": "2022508415", "国際公開番号": "WO2020999999"}),
            _row("SP", "WO2020999999", "", {"国際公開番号": "WO2020999999"}),
            _row("SP", "WO2020999999", "国際", {"国際公開番号": "WO2020999999", "出願人": "丁", "要約": "要約W"}),
            _row("T", "2023500000", "公表のみ", {"国際公開番号": "WO2021888888", "出願人 （審）": "戊"}),
        ]
    )


def test_build_index_matches_by_kind_and_doc_number():
    index, fields = build_index(_csv_df(), PRIORITY["権利者優先"])
    assert {"title", "applicant", "abstract", "status"} <= fields
    assert "inventor" not in fields
    assert index["pub"]["2020123456"]["title"] == "装置"
    assert index["pub"]["2020123456"]["applicant"] == "甲株式会社 | 乙株式会社"
    assert index["pub"]["2020123456"]["status"] == "失効"
    assert index["reg"]["6543210"]["title"] == "方法"
    assert index["reg"]["6543210"]["applicant"] == "丙株式会社"
    assert index["pub"]["1988186278"]["title"] == "トナー補給機構"
    assert index["kokoku"]["1995111600"]["title"] == "トナ−補給機構"
    assert index["wo"]["WO2020999999"]["title"] == "国際"
    assert index["wo"]["WO2021888888"]["title"] == "公表のみ"
    assert index["wo"]["WO2021888888"]["applicant"] == "戊"

    index2, _ = build_index(_csv_df(), PRIORITY["出願人優先"])
    assert index2["reg"]["6543210"]["applicant"] == "甲株式会社"


def test_build_index_requires_kind_and_doc_columns():
    with pytest.raises(ValueError):
        build_index(pd.DataFrame([{"公報番号": "1", "発明（考案）名称": "x"}]), PRIORITY["権利者優先"])


def test_build_index_without_source_columns():
    with pytest.raises(ValueError):
        build_index(pd.DataFrame([{"公報種別": "A", "公報番号": "1"}]), PRIORITY["権利者優先"])


def test_substitute_rows():
    index, fields = build_index(_csv_df(), PRIORITY["権利者優先"])
    rows = [
        {"公報番号": "JP2020123456A", "タイトル": "Device", "出願人/権利者": "A", "抄録": "abst", "ステータス": "有効"},
        {"公報番号": "JP6543210B2", "タイトル": "Method", "出願人/権利者": "B", "抄録": "", "ステータス": "有効"},
        {"公報番号": "JP2021000001A", "タイトル": "X", "出願人/権利者": "C", "抄録": "", "ステータス": ""},
        {"公報番号": "US1234567B2", "タイトル": "Y", "出願人/権利者": "D", "抄録": "", "ステータス": ""},
        {"公報番号": "JP63186278A", "タイトル": "Toner", "出願人/権利者": "E", "抄録": "", "ステータス": ""},
    ]
    result = substitute_rows(rows, index, fields, ["公報番号", "タイトル", "出願人/権利者", "抄録", "発明者"])

    out = result["rows"]
    assert out[0]["タイトル"] == "装置"
    assert out[0]["抄録"] == "abst"  # empty CSV value keeps original
    assert out[0]["ステータス"] == "有効"  # not a selected field
    assert out[1]["タイトル"] == "方法"
    assert out[1]["出願人/権利者"] == "丙株式会社"
    assert out[1]["抄録"] == "要約B"
    assert out[3] == rows[3]
    assert out[4]["タイトル"] == "トナー補給機構"
    assert rows[0]["タイトル"] == "Device"
    assert result["target"] == 4
    assert len(result["changes"]) == 3
    assert result["unmatched"] == [{"公報番号": "JP2021000001A"}]
    assert result["replaced"] == ["タイトル", "出願人/権利者", "抄録"]
    assert result["skipped"] == ["発明者"]


def test_read_csv_encodings():
    text = "公報番号,発明（考案）名称\n1,装置\n"
    assert read_csv(text.encode("cp932")).iloc[0, 1] == "装置"
    assert read_csv(text.encode("utf-8-sig")).iloc[0, 1] == "装置"
