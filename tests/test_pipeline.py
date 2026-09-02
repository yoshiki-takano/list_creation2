# -*- coding: utf-8 -*-
import pandas as pd

from pipeline import (
    append_missing_input_pub_rows,
    apply_input_overrides,
    build_input_record_map,
    build_phase1_doc_fields,
    build_phase1_search_by_app_fields,
    build_phase1_search_by_guid_fields,
    compute_api_target_fields,
    dedupe_rows_by_pubnum,
    reorder_rows_by_input_pubnums,
    resolve_input_columns,
)


# ----------------------------------------------------------------
# 出力行の整形
# ----------------------------------------------------------------
def test_dedupe_rows_by_pubnum_fills_blanks_from_later_rows():
    rows = [
        {"公報番号": "JP1A", "タイトル": "", "出願日": "2020-01-01"},
        {"公報番号": "jp1a", "タイトル": "Title", "出願日": "2021-01-01"},
        {"公報番号": "JP2A", "タイトル": "Other"},
        {"公報番号": ""},
    ]
    out = dedupe_rows_by_pubnum(rows)
    assert [r["公報番号"] for r in out] == ["JP1A", "JP2A"]
    # 空欄のみ後続行で補完し、既存値は保持する
    assert out[0]["タイトル"] == "Title"
    assert out[0]["出願日"] == "2020-01-01"


def test_reorder_rows_by_input_pubnums_is_stable():
    rows = [
        {"公報番号": "JP3A"},
        {"公報番号": "JP1A"},
        {"公報番号": "UNKNOWN"},
        {"公報番号": "JP2A"},
    ]
    out = reorder_rows_by_input_pubnums(rows, ["JP1A", "JP2A", "JP3A"])
    assert [r["公報番号"] for r in out] == ["JP1A", "JP2A", "JP3A", "UNKNOWN"]


def test_reorder_rows_by_input_pubnums_noop_without_input():
    rows = [{"公報番号": "JP1A"}]
    assert reorder_rows_by_input_pubnums(rows, []) is rows


def test_append_missing_input_pub_rows_adds_placeholder():
    rows = [{"公報番号": "JP1A"}]
    out = append_missing_input_pub_rows(rows, ["JP1A", "us2b"])
    assert len(out) == 2
    assert out[1] == {"国コード": "US", "公報番号": "US2B", "ステータス": ""}


# ----------------------------------------------------------------
# 入力ファイルとの突き合わせ
# ----------------------------------------------------------------
def test_build_input_record_map_first_wins():
    df = pd.DataFrame({"公報番号": ["JP1A", "JP1A"], "ランク": ["A", "B"]})
    record_map = build_input_record_map(df, "公報番号")
    assert record_map["JP1A"]["ランク"] == "A"


def test_resolve_input_columns_matches_normalized_names():
    df = pd.DataFrame(columns=["公報番号", "PUBLICATION_DATE", "無関係"])
    resolved = resolve_input_columns(df, ["公報番号", "公開日", "発明者"])
    assert resolved == {"公報番号": "公報番号", "公開日": "PUBLICATION_DATE"}


def test_compute_api_target_fields_with_input_priority():
    api_target, covered = compute_api_target_fields(
        selected_fields=["公報番号", "公開日", "ランク"],
        resolved_input_cols={"公開日": "PUBLICATION_DATE"},
        use_input_priority=True,
    )
    assert covered == {"公開日"}
    assert api_target == {"公報番号", "ランク"}


def test_compute_api_target_fields_without_input_priority_excludes_input_only():
    api_target, covered = compute_api_target_fields(
        selected_fields=["公報番号", "公開日", "ランク"],
        resolved_input_cols={"公開日": "PUBLICATION_DATE"},
        use_input_priority=False,
    )
    assert covered == {"公開日"}
    # 入力専用列（ランク）は API 取得対象から外れる
    assert api_target == {"公報番号", "公開日"}


def test_apply_input_overrides_with_priority_overwrites_api_values():
    rows = [{"公報番号": "JP1A", "公開日": "2020-01-01", "ランク": ""}]
    apply_input_overrides(
        rows=rows,
        input_record_map={"JP1A": {"PUBLICATION_DATE": "1999-12-31", "RANK": "A"}},
        resolved_input_cols={"公開日": "PUBLICATION_DATE", "ランク": "RANK"},
        target_fields=["公開日", "ランク"],
        use_input_priority=True,
    )
    assert rows[0]["公開日"] == "1999-12-31"
    assert rows[0]["ランク"] == "A"


def test_apply_input_overrides_without_priority_touches_input_only_fields():
    rows = [{"公報番号": "JP1A", "公開日": "2020-01-01", "ランク": ""}]
    apply_input_overrides(
        rows=rows,
        input_record_map={"JP1A": {"PUBLICATION_DATE": "1999-12-31", "RANK": "A"}},
        resolved_input_cols={"公開日": "PUBLICATION_DATE", "ランク": "RANK"},
        target_fields=["公開日", "ランク"],
        use_input_priority=False,
    )
    assert rows[0]["公開日"] == "2020-01-01"
    assert rows[0]["ランク"] == "A"


# ----------------------------------------------------------------
# API リクエスト項目の組み立て
# ----------------------------------------------------------------
def test_build_phase1_search_by_guid_fields():
    assert build_phase1_search_by_guid_fields(set()) == ["GUID"]
    assert build_phase1_search_by_guid_fields({"公開日", "DSI index"}) == [
        "GUID",
        "PUBLICATION_DATE",
        "DSI_STRENGTH_INDEX",
    ]


def test_build_phase1_search_by_app_fields():
    assert build_phase1_search_by_app_fields(set()) == [
        "APPLICATION_NUMBER",
        "PUBLICATION_NUMBER",
    ]
    assert build_phase1_search_by_app_fields({"出願日"}) == [
        "APPLICATION_NUMBER",
        "PUBLICATION_NUMBER",
        "APPLICATION_DATE",
    ]


def test_build_phase1_doc_fields():
    assert build_phase1_doc_fields(set()) == ["GUID"]
    assert build_phase1_doc_fields({"ステータス"}) == [
        "GUID",
        "PUBLICATION_NUMBER",
        "DEAD_ALIVE_STATUS",
    ]
    assert build_phase1_doc_fields({"五庁有効ファミリ"}) == [
        "GUID",
        "DWPI_ACCESSION_NUMBER",
    ]
