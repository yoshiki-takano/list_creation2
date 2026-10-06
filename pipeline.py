# -*- coding: utf-8 -*-
"""公報番号リストから出力行を組み立てるパイプライン処理。

進捗と警告は Streamlit のウィジェットへ直接出力する。
"""

from collections import OrderedDict

import pandas as pd
import requests
import streamlit as st

import patent_core
from api_client import (
    fetch_assignee_codes_by_guid,
    fetch_guid_map_by_publication_numbers,
    fetch_phase1_doc_fields_by_guid,
    fetch_phase1_search_fields_by_publication_number,
    fetch_publication_docs_tolerant,
    fetch_titles_by_guid,
    search_docs_with_basic_in_fallback_tolerant,
    search_guid_docs_with_string_fallback,
)
from constants import (
    DEFAULT_FAMILY_COUNTRIES,
    FAMILY_OUTPUT_FIELDS,
    HEAVY_OUTPUT_FIELDS,
    INPUT_FIELD_CANDIDATES,
    INPUT_ONLY_FIELDS,
    PHASE1_DOC_DEPENDENT_FIELDS,
    PHASE1_SEARCH_FIELDS,
    SINGLE_RETRY_LIMIT,
    normalize_family_countries,
)
from text_utils import (
    extract_publication_numbers,
    guid_last8_to_date,
    is_kr_registered,
    is_nonempty_text,
    norm_col_name,
    normalize_pubnum_key,
    split_pipe_values,
    to_text_keep_zero,
)

FIELDS_REQ_HEAVY = patent_core.FIELDS_REQ_HEAVY

# KR 補完のフォールバック検索で取得する項目
_KR_SUPPLEMENT_FIELDS = [
    "DWPI_ACCESSION_NUMBER",
    "APPLICATION_NUMBER",
    "PUBLICATION_NUMBER",
    "APPLICATION_DATE",
    "ASSIGNEE_NAME",
    "INVENTOR_NAME",
    "CPC_CURRENT",
]


# ================================================================
# 入力ファイルとの突き合わせ
# ================================================================
def build_input_record_map(df: pd.DataFrame, publication_col: str) -> dict[str, dict]:
    """入力行を公報番号単位にマップする（同一公報番号は先勝ち）。"""
    record_map: dict[str, dict] = {}
    for _, row in df.iterrows():
        pubs, _ = extract_publication_numbers(pd.Series([row.get(publication_col)]))
        if not pubs:
            continue
        row_dict = row.to_dict()
        for pub in pubs:
            if pub not in record_map:
                record_map[pub] = row_dict
    return record_map


def resolve_input_columns(df: pd.DataFrame, target_fields: list[str]) -> dict[str, str]:
    """出力項目ごとに、入力ファイルの対応列名を解決する。"""
    norm_idx = {norm_col_name(c): c for c in df.columns}
    resolved: dict[str, str] = {}
    for field in target_fields:
        candidates = INPUT_FIELD_CANDIDATES.get(field, [field])
        for c in candidates:
            actual = norm_idx.get(norm_col_name(c))
            if actual:
                resolved[field] = actual
                break
    return resolved


def compute_api_target_fields(
    selected_fields: list[str],
    resolved_input_cols: dict[str, str],
    use_input_priority: bool,
) -> tuple[set[str], set[str]]:
    """入力列充足状況から API 取得が必要な出力項目を算出する。"""
    selected = set(selected_fields)
    input_covered = {f for f in selected if f in resolved_input_cols}

    if use_input_priority:
        api_target = selected - input_covered
    else:
        # 既存仕様: 入力専用列は API 取得対象にしない
        api_target = {f for f in selected if f not in INPUT_ONLY_FIELDS}

    return api_target, input_covered


_INPUT_STATUS_MAP = {
    "ALIVE": "有効",
    "INDETERMINATE": "有効",
    "DEAD": "失効",
}


def _normalize_input_status(value: str) -> str:
    """入力のステータス値(Alive/Indeterminate/Dead 等)を 有効/失効 に揃える。未知の値はそのまま返す。"""
    key = value.strip().upper()
    if key in _INPUT_STATUS_MAP:
        return _INPUT_STATUS_MAP[key]
    if key in ("A", "I", "D"):
        return patent_core.map_status(key)
    return value


def apply_input_overrides(
    rows: list[dict],
    input_record_map: dict[str, dict],
    resolved_input_cols: dict[str, str],
    target_fields: list[str],
    use_input_priority: bool,
) -> list[dict]:
    """必要に応じて API 値を入力ファイル値で上書きする。"""
    for row in rows:
        pub = str(row.get("公報番号", "")).strip().upper()
        src = input_record_map.get(pub)
        if not src:
            continue
        for field in target_fields:
            if (not use_input_priority) and (field not in INPUT_ONLY_FIELDS):
                continue
            src_col = resolved_input_cols.get(field)
            if not src_col:
                continue
            value = src.get(src_col)
            if pd.notna(value) and str(value).strip() != "":
                text = str(value).strip()
                row[field] = _normalize_input_status(text) if field == "ステータス" else text
    return rows


# ================================================================
# API リクエスト項目の組み立て
# ================================================================
def build_phase1_search_by_guid_fields(api_target_fields: set[str]) -> list[str]:
    fields = ["GUID"]
    if "公開日" in api_target_fields:
        fields.append("PUBLICATION_DATE")
    if "出願日" in api_target_fields:
        fields.append("APPLICATION_DATE")
    if "DSI index" in api_target_fields:
        fields.append("DSI_STRENGTH_INDEX")
    return fields


def build_phase1_search_by_app_fields(api_target_fields: set[str]) -> list[str]:
    fields = ["APPLICATION_NUMBER", "PUBLICATION_NUMBER"]
    if "公開日" in api_target_fields:
        fields.append("PUBLICATION_DATE")
    if "出願日" in api_target_fields:
        fields.append("APPLICATION_DATE")
    if "DSI index" in api_target_fields:
        fields.append("DSI_STRENGTH_INDEX")
    return list(OrderedDict.fromkeys(fields))


def build_phase1_doc_fields(api_target_fields: set[str]) -> list[str]:
    fields = ["GUID"]
    if (FAMILY_OUTPUT_FIELDS & api_target_fields) or ("ファミリ番号" in api_target_fields):
        fields.append("DWPI_ACCESSION_NUMBER")
    if PHASE1_DOC_DEPENDENT_FIELDS & api_target_fields:
        fields.append("PUBLICATION_NUMBER")
    if "ステータス" in api_target_fields:
        fields.append("DEAD_ALIVE_STATUS")
    # 日付・DSI は APPLICATION_NUMBER 検索で補完するため、出願番号も必要
    if {"出願番号", "公開番号", "登録番号", "出願日", "公開日", "DSI index"} & api_target_fields:
        fields.append("APPLICATION_NUMBER")
    if "登録日" in api_target_fields:
        fields.append("GRANT_DATE")
    if "DWPIタイトル" in api_target_fields:
        fields.append("DWPI_TITLE")
    return list(OrderedDict.fromkeys(fields))


# ================================================================
# 出力行の整形
# ================================================================
def reorder_rows_by_input_pubnums(rows: list[dict], input_pub_numbers: list[str]) -> list[dict]:
    """入力ファイルでの公報番号順に rows を安定ソートする。"""
    if not rows or not input_pub_numbers:
        return rows

    order_index: dict[str, int] = {}
    for idx, pn in enumerate(input_pub_numbers):
        key = str(pn).strip().upper()
        if key and key not in order_index:
            order_index[key] = idx

    unknown_base = len(order_index)
    indexed_rows = list(enumerate(rows))

    indexed_rows.sort(
        key=lambda pair: (
            order_index.get(str(pair[1].get("公報番号", "")).strip().upper(), unknown_base),
            pair[0],
        )
    )
    return [r for _, r in indexed_rows]


def dedupe_rows_by_pubnum(rows: list[dict]) -> list[dict]:
    """公報番号が重複する行を1行にまとめる（空欄は後続行で補完）。"""
    merged: OrderedDict[str, dict] = OrderedDict()
    for row in rows:
        key = str(row.get("公報番号", "")).strip().upper()
        if not key:
            continue
        if key not in merged:
            merged[key] = dict(row)
            continue
        base = merged[key]
        for col, val in row.items():
            if col not in base or str(base.get(col, "")).strip() == "":
                if val is not None and str(val).strip() != "":
                    base[col] = val
    return list(merged.values())


def append_missing_input_pub_rows(rows: list[dict], input_pub_numbers: list[str]) -> list[dict]:
    """APIで未返却だった入力公報番号を空行として補完する。"""
    out = list(rows)
    existing = {
        str(r.get("公報番号", "")).strip().upper()
        for r in out
        if str(r.get("公報番号", "")).strip()
    }
    for pn in input_pub_numbers:
        key = str(pn).strip().upper()
        if not key or key in existing:
            continue
        out.append({
            "国コード": key[:2] if len(key) >= 2 else "",
            "公報番号": key,
            "ステータス": "",
        })
        existing.add(key)
    return out


# ================================================================
# HEAVY フィールドの取りこぼし回復
# ================================================================
def _doc_needs_heavy_recovery(doc: dict) -> bool:
    """重フィールド由来の主要3項目がすべて空なら再取得対象とみなす。"""
    pub = str(doc.get("PUBLICATION_NUMBER", "")).strip()
    if not pub:
        return False

    has_assignee = is_nonempty_text(doc.get("_ASSIGNEE_CANDIDATES"))
    has_inventor = is_nonempty_text(doc.get("_INVENTOR_CANDIDATES"))
    has_classification = is_nonempty_text(doc.get("CPC_CURRENT")) or is_nonempty_text(doc.get("JP_CLASS_FI_CODE"))

    return not (has_assignee or has_inventor or has_classification)


def _recover_heavy_fields_if_needed(merged_docs: list[dict], api_key: str) -> dict[str, int]:
    """HEAVY取得で取りこぼした公報を対象に再照会して再マージする。"""
    targets = list(OrderedDict.fromkeys(
        str(d.get("PUBLICATION_NUMBER", "")).strip()
        for d in merged_docs
        if _doc_needs_heavy_recovery(d)
    ))
    if not targets:
        return {"targeted": 0, "retried_docs": 0, "unresolved": 0}

    retried_docs = 0

    # 1) まず対象をまとめて再照会
    docs_retry, _ = fetch_publication_docs_tolerant(targets, FIELDS_REQ_HEAVY, api_key)
    if docs_retry:
        patent_core.merge_heavy_fields(merged_docs, docs_retry)
        retried_docs += len(docs_retry)

    unresolved = list(OrderedDict.fromkeys(
        str(d.get("PUBLICATION_NUMBER", "")).strip()
        for d in merged_docs
        if _doc_needs_heavy_recovery(d)
    ))

    # 2) まだ空なら単票で再照会（バッチ応答揺れ対策）
    if len(unresolved) > SINGLE_RETRY_LIMIT:
        st.warning(
            f"Phase 3: 単票再照会は上限 {SINGLE_RETRY_LIMIT} 件までとし、"
            f"残り {len(unresolved) - SINGLE_RETRY_LIMIT} 件はスキップしました。"
        )
    for pub in unresolved[:SINGLE_RETRY_LIMIT]:
        one_docs, _ = fetch_publication_docs_tolerant([pub], FIELDS_REQ_HEAVY, api_key)
        if one_docs:
            patent_core.merge_heavy_fields(merged_docs, one_docs)
            retried_docs += len(one_docs)

    unresolved_after = list(OrderedDict.fromkeys(
        str(d.get("PUBLICATION_NUMBER", "")).strip()
        for d in merged_docs
        if _doc_needs_heavy_recovery(d)
    ))

    return {
        "targeted": len(targets),
        "retried_docs": retried_docs,
        "unresolved": len(unresolved_after),
    }


# ================================================================
# KR 登録特有の補完処理
# ================================================================
def _supplement_kr_registered_in_merged(merged_docs: list[dict], api_key: str) -> None:
    """KR 登録公報で空白フィールドを補完する（Phase 10.5）。

    Step 1: 公開日が空なら GUID 末尾8桁から生成。
    Step 2: 出願日・出願人・発明者・特許分類が空なら DWPI_ACCESSION_NUMBER 検索で補完。
            DWPI_ACCESSION_NUMBER が不在または検索失敗の場合は PUBLICATION_NUMBER 直接検索にフォールバック。
    """
    _split_assignee = patent_core._split_assignee_items
    _split_inventor = patent_core._split_inventor_items
    _norm_cpc = patent_core.normalize_cpc_cell

    def _safe_tolerant_search(field_name: str, vals: list[str]) -> tuple[list[dict], list[str]]:
        """KR補完用の安全検索。失敗時は警告して空結果を返し、処理全体は継続する。"""
        try:
            return search_docs_with_basic_in_fallback_tolerant(
                field_name,
                vals,
                _KR_SUPPLEMENT_FIELDS,
                api_key,
                split_size=40,
                timeout=(10, 120),
            )
        except Exception as e:
            st.warning(f"Phase 10.5: {field_name} 検索で一時エラーのため補完を一部スキップしました ({e})")
            return [], vals

    # Step 1: GUID 末尾8桁 → 公開日
    for d in merged_docs:
        pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
        if not is_kr_registered(pub):
            continue
        if str(d.get("PUBLICATION_DATE", "") or "").strip():
            continue
        guid = str(d.get("GUID", "") or "").strip()
        if not guid:
            continue
        date_str = guid_last8_to_date(guid)
        if date_str:
            d["PUBLICATION_DATE"] = date_str

    def _apply_supplement_records(doc: dict, doc_pub: str, records: list[dict]) -> None:
        """records の先頭から有効値を取り出して doc の空フィールドを埋める。"""
        same = [r for r in records if str(r.get("PUBLICATION_NUMBER", "") or "").strip().upper() == doc_pub.upper()]
        kr_other = [r for r in records if r not in same and str(r.get("PUBLICATION_NUMBER", "") or "").startswith("KR")]
        rest = [r for r in records if r not in same and r not in kr_other]
        prefer_order = same + kr_other + rest

        # APPLICATION_DATE
        if not str(doc.get("APPLICATION_DATE", "") or "").strip():
            for r in prefer_order:
                v = str(r.get("APPLICATION_DATE", "") or "").strip()
                if v:
                    doc["APPLICATION_DATE"] = v
                    break

        # _ASSIGNEE_CANDIDATES
        if not is_nonempty_text(doc.get("_ASSIGNEE_CANDIDATES")):
            buf = list(doc.get("_ASSIGNEE_CANDIDATES") or [])
            for r in prefer_order:
                v = r.get("ASSIGNEE_NAME")
                if not v:
                    continue
                if isinstance(v, str) and v.strip():
                    buf.extend(_split_assignee(v))
                elif isinstance(v, (list, tuple, set)):
                    for item in v:
                        buf.extend(_split_assignee(str(item)))
                if buf:
                    break
            doc["_ASSIGNEE_CANDIDATES"] = list(OrderedDict.fromkeys(x for x in buf if x))

        # _INVENTOR_CANDIDATES
        if not is_nonempty_text(doc.get("_INVENTOR_CANDIDATES")):
            buf = list(doc.get("_INVENTOR_CANDIDATES") or [])
            for r in prefer_order:
                v = r.get("INVENTOR_NAME")
                if not v:
                    continue
                if isinstance(v, str) and v.strip():
                    buf.extend(_split_inventor(v))
                elif isinstance(v, (list, tuple, set)):
                    for item in v:
                        buf.extend(_split_inventor(str(item)))
                if buf:
                    break
            doc["_INVENTOR_CANDIDATES"] = list(OrderedDict.fromkeys(x for x in buf if x))

        # CPC_CURRENT
        if not str(doc.get("CPC_CURRENT", "") or "").strip():
            for r in prefer_order:
                v = r.get("CPC_CURRENT")
                if not v:
                    continue
                if isinstance(v, str) and v.strip():
                    doc["CPC_CURRENT"] = v.strip()
                    break
                elif isinstance(v, (list, tuple, set)):
                    items = [str(x).strip() for x in v if str(x).strip()]
                    if items:
                        doc["CPC_CURRENT"] = _norm_cpc(items)
                        break

    # --- 補完対象の振り分け ---
    # target_accs_by_pub: DWPI_ACCESSION_NUMBER がある場合（優先）
    # target_pubs_direct: DWPI_ACCESSION_NUMBER が不在の場合（PUBLICATION_NUMBER 検索にフォールバック）
    target_accs_by_pub: dict[str, str] = {}
    target_pubs_direct: list[str] = []
    for d in merged_docs:
        pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
        if not is_kr_registered(pub):
            continue
        missing = (
            not str(d.get("APPLICATION_DATE", "") or "").strip()
            or not is_nonempty_text(d.get("_ASSIGNEE_CANDIDATES"))
            or not is_nonempty_text(d.get("_INVENTOR_CANDIDATES"))
            or not str(d.get("CPC_CURRENT", "") or "").strip()
        )
        if not missing:
            continue
        acc = str(d.get("DWPI_ACCESSION_NUMBER", "") or "").strip()
        if acc:
            target_accs_by_pub[pub] = acc
        else:
            target_pubs_direct.append(pub)

    if not target_accs_by_pub and not target_pubs_direct:
        return

    # --- DWPI_ACCESSION_NUMBER ベース検索 ---
    if target_accs_by_pub:
        accs = list(OrderedDict.fromkeys(target_accs_by_pub.values()))
        dwpi_docs, bad_accs = _safe_tolerant_search("DWPI_ACCESSION_NUMBER", accs)

        # 400/500 で失敗した accession に対応する pub は PUBLICATION_NUMBER 検索にフォールバック
        bad_acc_set = set(bad_accs)
        for pub_key, acc_val in target_accs_by_pub.items():
            if acc_val in bad_acc_set:
                target_pubs_direct.append(pub_key)

        # accession → list of records
        acc_docs: dict[str, list[dict]] = {}
        for doc in dwpi_docs:
            acc_key = str(doc.get("DWPI_ACCESSION_NUMBER", "") or "").strip()
            if acc_key:
                acc_docs.setdefault(acc_key, []).append(doc)

        for d in merged_docs:
            pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
            if pub not in target_accs_by_pub:
                continue
            acc = target_accs_by_pub[pub]
            if acc in bad_acc_set:
                continue  # フォールバック検索で再試行
            records = acc_docs.get(acc, [])
            if not records:
                continue
            _apply_supplement_records(d, pub, records)

    # --- PUBLICATION_NUMBER ベースのフォールバック検索 ---
    if target_pubs_direct:
        target_pubs_direct = list(OrderedDict.fromkeys(target_pubs_direct))
        pub_fallback_docs, _ = _safe_tolerant_search("PUBLICATION_NUMBER", target_pubs_direct)

        # pub_upper → list of records
        pub_fallback_map: dict[str, list[dict]] = {}
        for doc in pub_fallback_docs:
            pn = str(doc.get("PUBLICATION_NUMBER", "") or "").strip().upper()
            if pn:
                pub_fallback_map.setdefault(pn, []).append(doc)

        target_pubs_direct_upper = {p.upper() for p in target_pubs_direct}
        for d in merged_docs:
            pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
            if pub.upper() not in target_pubs_direct_upper:
                continue
            records = pub_fallback_map.get(pub.upper(), [])
            if not records:
                continue
            _apply_supplement_records(d, pub, records)

    # --- APPLICATION_NUMBER ベースの最終フォールバック検索 ---
    # DWPI_ACCESSION_NUMBER / PUBLICATION_NUMBER 検索後もなお欠損があるものを対象とする
    def _still_missing(doc: dict) -> bool:
        return (
            not str(doc.get("APPLICATION_DATE", "") or "").strip()
            or not is_nonempty_text(doc.get("_ASSIGNEE_CANDIDATES"))
            or not is_nonempty_text(doc.get("_INVENTOR_CANDIDATES"))
            or not str(doc.get("CPC_CURRENT", "") or "").strip()
        )

    target_apps_by_pub: dict[str, str] = {}
    for d in merged_docs:
        pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
        if not is_kr_registered(pub):
            continue
        if not _still_missing(d):
            continue
        app = str(d.get("APPLICATION_NUMBER", "") or "").strip()
        if app:
            target_apps_by_pub[pub] = app

    if target_apps_by_pub:
        apps = list(OrderedDict.fromkeys(target_apps_by_pub.values()))
        app_fallback_docs, _ = _safe_tolerant_search("APPLICATION_NUMBER", apps)

        # app_upper -> list of records
        app_fallback_map: dict[str, list[dict]] = {}
        for doc in app_fallback_docs:
            an = str(doc.get("APPLICATION_NUMBER", "") or "").strip().upper()
            if an:
                app_fallback_map.setdefault(an, []).append(doc)

        for d in merged_docs:
            pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
            if pub not in target_apps_by_pub:
                continue
            app_key = target_apps_by_pub[pub].upper()
            records = app_fallback_map.get(app_key, [])
            if not records:
                continue
            _apply_supplement_records(d, pub, records)


def _supplement_kr_registered_in_rows(
    rows: list[dict],
    family_countries: list[str] | None = None,
) -> None:
    """KR 登録公報の出力行に登録番号・ファミリ情報を補完する。

    - 登録番号: 空なら公報番号を代入
    - DWPIファミリ: 自身が含まれていなければ " | " 区切りで追加
    - ステータスに基づき五庁有効/五庁失効ファミリにも追加
    """
    SEP = " | "
    family_country_set = set(normalize_family_countries(family_countries or DEFAULT_FAMILY_COUNTRIES))
    for row in rows:
        pub = str(row.get("公報番号", "") or "").strip()
        if not is_kr_registered(pub):
            continue

        # 登録番号: 空なら公報番号
        if not str(row.get("登録番号", "") or "").strip():
            row["登録番号"] = pub

        # DWPIファミリ: 自身を追加（なければ）
        dwpi_fam = str(row.get("DWPIファミリ", "") or "").strip()
        existing_fam = [x.strip() for x in dwpi_fam.split("|") if x.strip()]
        if pub not in existing_fam:
            row["DWPIファミリ"] = dwpi_fam + SEP + pub if dwpi_fam else pub

        # ステータスに基づき五庁有効/五庁失効ファミリに追加
        status = str(row.get("ステータス", "") or "").strip()
        country = pub[:2].upper()
        if country in family_country_set:
            if status == "有効":
                five_col = "五庁有効ファミリ"
            elif status == "失効":
                five_col = "五庁失効ファミリ"
            else:
                five_col = None
            if five_col:
                five_val = str(row.get(five_col, "") or "").strip()
                five_pubs = [x.strip() for x in five_val.split("|") if x.strip()]
                if pub not in five_pubs:
                    row[five_col] = five_val + SEP + pub if five_val else pub


# ================================================================
# DSI / 抄録の最終補完
# ================================================================
def _supplement_dsi_for_merged_docs(merged_docs: list[dict], api_key: str) -> None:
    """最終補完として DSI_STRENGTH_INDEX を再取得して埋める。"""
    target_pubs = list(OrderedDict.fromkeys(
        str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        for d in merged_docs
        if str(d.get("PUBLICATION_NUMBER", "") or "").strip()
        and not to_text_keep_zero(d.get("DSI_STRENGTH_INDEX"))
    ))
    if not target_pubs:
        return

    pub_map = fetch_phase1_search_fields_by_publication_number(target_pubs, api_key)

    for d in merged_docs:
        if to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")):
            continue
        pub_key = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        if not pub_key:
            continue
        rec = pub_map.get(pub_key) or {}
        dsi = to_text_keep_zero(rec.get("DSI_STRENGTH_INDEX"))
        if dsi:
            d["DSI_STRENGTH_INDEX"] = dsi


def supplement_dsi_for_rows(rows: list[dict], api_key: str) -> None:
    """出力行の DSI index が空欄なら、PUBLICATION_NUMBER 検索で最終補完する。"""
    targets: list[tuple[int, str]] = []
    pubs_for_query: list[str] = []

    for i, row in enumerate(rows):
        if to_text_keep_zero(row.get("DSI index")):
            continue
        pub = str(row.get("公報番号", "") or "").strip()
        if not pub:
            continue
        targets.append((i, pub))
        pubs_for_query.append(pub)

    pubs_for_query = list(OrderedDict.fromkeys(pubs_for_query))
    if not pubs_for_query:
        return

    docs, _ = search_docs_with_basic_in_fallback_tolerant(
        "PUBLICATION_NUMBER",
        pubs_for_query,
        ["PUBLICATION_NUMBER", "DSI_STRENGTH_INDEX"],
        api_key,
        timeout=(10, 120),
    )

    dsi_map: dict[str, str] = {}
    for d in docs:
        pub = normalize_pubnum_key(str(d.get("PUBLICATION_NUMBER", "") or ""))
        dsi = to_text_keep_zero(d.get("DSI_STRENGTH_INDEX"))
        if pub and dsi and pub not in dsi_map:
            dsi_map[pub] = dsi

    for idx, pub in targets:
        if to_text_keep_zero(rows[idx].get("DSI index")):
            continue
        dsi = dsi_map.get(normalize_pubnum_key(pub), "")
        if dsi:
            rows[idx]["DSI index"] = dsi


def supplement_jp_registered_author_abstracts(rows: list[dict], api_key: str) -> None:
    """JP登録行の抄録を、公開番号のGUID経由で取得した抄録で上書きする。"""
    candidate_pubnums: list[str] = []
    target_rows: list[tuple[int, list[str]]] = []

    for idx, row in enumerate(rows):
        country = str(row.get("国コード", "") or "").strip().upper()
        if country != "JP":
            continue

        current_pub = str(row.get("公報番号", "") or "").strip().upper()
        registered_pub = str(row.get("登録番号", "") or "").strip().upper()
        publication_numbers = [p.upper() for p in split_pipe_values(row.get("公開番号", ""))]
        if not publication_numbers:
            continue

        is_registered_row = bool(registered_pub) or current_pub not in publication_numbers
        if not is_registered_row:
            continue

        target_rows.append((idx, publication_numbers))
        candidate_pubnums.extend(publication_numbers)

    candidate_pubnums = list(OrderedDict.fromkeys(candidate_pubnums))
    if not candidate_pubnums:
        return

    guid_map = fetch_guid_map_by_publication_numbers(candidate_pubnums, api_key)
    target_guids = list(OrderedDict.fromkeys(
        guid_map.get(pub, "")
        for pub in candidate_pubnums
        if guid_map.get(pub, "")
    ))
    if not target_guids:
        return

    author_abstract_map = patent_core.fetch_author_abstracts_by_guid(target_guids, api_key)

    for idx, publication_numbers in target_rows:
        for pub in publication_numbers:
            guid = guid_map.get(pub, "")
            abstract_text = str(author_abstract_map.get(guid, "") or "").strip()
            if abstract_text:
                rows[idx]["抄録"] = abstract_text
                break


# ================================================================
# メインパイプライン
# ================================================================
def run_pipeline(
    pub_numbers: list[str],
    api_key: str,
    include_dwpi_abstract: bool,
    include_author_abstract: bool,
    include_claims: bool = False,
    family_countries: list[str] | None = None,
    api_target_fields: set[str] | None = None,
) -> list[dict]:
    """patent_core.py の main() 相当処理"""
    api_target_fields = set(api_target_fields or set())
    needs_any_api = bool(api_target_fields)
    need_heavy = bool(HEAVY_OUTPUT_FIELDS & api_target_fields)
    need_family = bool(FAMILY_OUTPUT_FIELDS & api_target_fields)
    need_dsi = "DSI index" in api_target_fields
    need_status = "ステータス" in api_target_fields
    need_pubdate = "公開日" in api_target_fields
    need_appdate = "出願日" in api_target_fields
    need_appnum = bool({"出願番号", "公開番号", "登録番号"} & api_target_fields)
    need_grant_date = "登録日" in api_target_fields
    need_dwpi_title = "DWPIタイトル" in api_target_fields
    need_title = "タイトル" in api_target_fields
    need_priorities = "優先権情報" in api_target_fields
    need_assignee_codes = "出願人コード" in api_target_fields

    if not needs_any_api:
        rows = append_missing_input_pub_rows([], pub_numbers)
        rows = reorder_rows_by_input_pubnums(rows, pub_numbers)
        return rows

    normalized_family_countries = normalize_family_countries(family_countries or DEFAULT_FAMILY_COUNTRIES)
    progress = st.progress(0, text="Phase 1: 公報番号で検索中...")

    # Phase 1
    docs, bad_light = fetch_publication_docs_tolerant(pub_numbers, PHASE1_SEARCH_FIELDS, api_key)
    bad_light_set = {str(x).strip().upper() for x in bad_light if str(x).strip()}

    # ベースドキュメント未返却の公報番号は単票で再取得を試みる
    found_pub_set = {
        str(d.get("PUBLICATION_NUMBER", "")).strip().upper()
        for d in docs
        if str(d.get("PUBLICATION_NUMBER", "")).strip()
    }
    missing_base = [
        str(pn).strip().upper()
        for pn in pub_numbers
        if str(pn).strip().upper() and str(pn).strip().upper() not in found_pub_set and str(pn).strip().upper() not in bad_light_set
    ]
    missing_base = list(OrderedDict.fromkeys(missing_base))

    if missing_base:
        retry_targets = missing_base[:SINGLE_RETRY_LIMIT]
        st.info(f"Phase 1: ベースドキュメント未返却 {len(missing_base)} 件に対して再取得を実行します。")
        if len(missing_base) > SINGLE_RETRY_LIMIT:
            st.warning(
                f"Phase 1: 単票再取得は上限 {SINGLE_RETRY_LIMIT} 件までとし、"
                f"残り {len(missing_base) - SINGLE_RETRY_LIMIT} 件はスキップしました。"
            )
        retry_docs: list[dict] = []
        retry_bad: list[str] = []
        for i, pn in enumerate(retry_targets, start=1):
            progress.progress(5, text=f"Phase 1: 単票再取得中 ({i}/{len(retry_targets)})...")
            one_docs, one_bad = fetch_publication_docs_tolerant([pn], PHASE1_SEARCH_FIELDS, api_key)
            if one_docs:
                retry_docs.extend(one_docs)
            if one_bad:
                retry_bad.extend(one_bad)

        if retry_docs:
            docs.extend(retry_docs)

        if retry_bad:
            bad_light_set.update(str(x).strip().upper() for x in retry_bad if str(x).strip())

        found_pub_set_after = {
            str(d.get("PUBLICATION_NUMBER", "")).strip().upper()
            for d in docs
            if str(d.get("PUBLICATION_NUMBER", "")).strip()
        }
        still_missing = [pn for pn in missing_base if pn not in found_pub_set_after]
        if still_missing:
            st.warning(
                f"Phase 1: 再取得後もベースドキュメント未返却が {len(still_missing)} 件あります。"
            )
            with st.expander("Phase 1 再取得後も未返却の公報番号（先頭20件）"):
                st.write(still_missing[:20])

    bad_light = list(OrderedDict.fromkeys(list(bad_light) + [x for x in bad_light_set if x]))
    if bad_light:
        st.warning(
            f"Phase 1: API 400要因の公報番号を {len(bad_light)} 件スキップしました。"
        )
        with st.expander("Phase 1 スキップ公報番号（先頭20件）"):
            st.write(bad_light[:20])

    # まず dsi 側と同じ最優先経路で、入力公報番号から日付/DSIを直接先取りする
    pub_search_map = {}
    if need_dsi:
        pub_search_map = fetch_phase1_search_fields_by_publication_number(pub_numbers, api_key)
    for d in docs:
        pub_key = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        if not pub_key:
            continue
        pub_rec = pub_search_map.get(pub_key) or {}
        if pub_rec:
            for k in ("DSI_STRENGTH_INDEX",):
                v = str(pub_rec.get(k, "") or "").strip()
                if v:
                    d[k] = v

    # GUID補完は二次経路（先取りで空の項目のみ補完）
    phase1_guids = list(OrderedDict.fromkeys(
        str(d.get("GUID", "")).strip()
        for d in docs
        if str(d.get("GUID", "")).strip()
    ))
    if phase1_guids:
        search_fields_map: dict[str, dict] = {}
        search_guid_fields = build_phase1_search_by_guid_fields(api_target_fields)
        if len(search_guid_fields) > 1:
            search_docs = search_guid_docs_with_string_fallback(phase1_guids, search_guid_fields, api_key)
            for d in search_docs:
                g = str(d.get("GUID", "") or "").strip()
                if not g:
                    continue
                search_fields_map[g] = {
                    "PUBLICATION_DATE": str(d.get("PUBLICATION_DATE", "") or "").strip(),
                    "APPLICATION_DATE": str(d.get("APPLICATION_DATE", "") or "").strip(),
                    "DSI_STRENGTH_INDEX": to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
                }

        doc_fields_map: dict[str, dict] = {}
        phase1_doc_fields = build_phase1_doc_fields(api_target_fields)
        if len(phase1_doc_fields) > 1:
            doc_fields_map = fetch_phase1_doc_fields_by_guid(phase1_guids, api_key, fields=phase1_doc_fields)

        # GUID検索で取れないケースに備え、APPLICATION_NUMBER での日付/DSI補完を準備
        app_search_map: dict[str, dict] = {}
        if need_appdate or need_pubdate or need_dsi:
            app_numbers_for_search = list(OrderedDict.fromkeys(
                str((doc_fields_map.get(g) or {}).get("APPLICATION_NUMBER", "")).strip()
                for g in phase1_guids
                if str((doc_fields_map.get(g) or {}).get("APPLICATION_NUMBER", "")).strip()
            ))
            app_search_fields = build_phase1_search_by_app_fields(api_target_fields)
            if len(app_search_fields) > 2:
                docs_by_app, bad_app = search_docs_with_basic_in_fallback_tolerant(
                    field_name="APPLICATION_NUMBER",
                    values=app_numbers_for_search,
                    fields=app_search_fields,
                    api_key=api_key,
                    split_size=40,
                )
                if bad_app:
                    st.warning(
                        f"Phase 1: APPLICATION_NUMBER 補完検索で 400 要因の値を {len(bad_app)} 件スキップしました。"
                    )
                for d in docs_by_app:
                    pub_no = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
                    app_no = str(d.get("APPLICATION_NUMBER", "") or "").strip()
                    rec = {
                        "PUBLICATION_DATE": str(d.get("PUBLICATION_DATE", "") or "").strip(),
                        "APPLICATION_DATE": str(d.get("APPLICATION_DATE", "") or "").strip(),
                        "DSI_STRENGTH_INDEX": to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
                    }
                    if pub_no:
                        app_search_map[pub_no] = rec
                    if app_no:
                        app_search_map[app_no] = rec

        for d in docs:
            g = str(d.get("GUID", "")).strip()

            search_rec = search_fields_map.get(g)
            if search_rec:
                for k in (
                    "PUBLICATION_DATE",
                    "APPLICATION_DATE",
                    "DSI_STRENGTH_INDEX",
                ):
                    if (k == "PUBLICATION_DATE" and not need_pubdate) or (k == "APPLICATION_DATE" and not need_appdate) or (k == "DSI_STRENGTH_INDEX" and not need_dsi):
                        continue
                    if str(d.get(k, "") or "").strip():
                        continue
                    v = str(search_rec.get(k, "") or "").strip()
                    if v:
                        d[k] = v

            rec = doc_fields_map.get(g)
            if not rec:
                continue
            for k in (
                "DWPI_ACCESSION_NUMBER",
                "PUBLICATION_NUMBER",
                "DEAD_ALIVE_STATUS",
                "APPLICATION_NUMBER",
                "GRANT_DATE",
                "DWPI_TITLE",
            ):
                if k == "DWPI_ACCESSION_NUMBER" and not (("ファミリ番号" in api_target_fields) or need_family):
                    continue
                if k == "DEAD_ALIVE_STATUS" and not need_status:
                    continue
                if k == "APPLICATION_NUMBER" and not need_appnum:
                    continue
                if k == "GRANT_DATE" and not need_grant_date:
                    continue
                if k == "DWPI_TITLE" and not need_dwpi_title:
                    continue
                v = str(rec.get(k, "") or "").strip()
                if v:
                    d[k] = v

            # ここまでで空の公開日/出願日/DSIは APPLICATION_NUMBER / PUBLICATION_NUMBER 検索で補完
            pub_key = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
            app_key = str(d.get("APPLICATION_NUMBER", "") or "").strip()
            app_rec = app_search_map.get(pub_key) or app_search_map.get(app_key) or {}
            if app_rec:
                for k in ("PUBLICATION_DATE", "APPLICATION_DATE", "DSI_STRENGTH_INDEX"):
                    if (k == "PUBLICATION_DATE" and not need_pubdate) or (k == "APPLICATION_DATE" and not need_appdate) or (k == "DSI_STRENGTH_INDEX" and not need_dsi):
                        continue
                    if str(d.get(k, "") or "").strip():
                        continue
                    v = str(app_rec.get(k, "") or "").strip()
                    if v:
                        d[k] = v

            # 公報番号の直接検索は最優先で先に適用済み

    progress.progress(15, text=f"Phase 1 完了: {len(docs)} 件取得")

    # Phase 2
    merged_docs = patent_core.aggregate_docs(docs)
    progress.progress(20, text=f"Phase 2 完了: {len(merged_docs)} 件に集約")

    # Phase 3 HEAVY
    if need_heavy:
        pubs_raw = list(OrderedDict.fromkeys(
            str(d.get("PUBLICATION_NUMBER", "")).strip()
            for d in merged_docs
            if str(d.get("PUBLICATION_NUMBER", "")).strip()
        ))
        pubs, heavy_invalid_samples = extract_publication_numbers(pd.Series(pubs_raw))
        if heavy_invalid_samples:
            st.warning(
                f"Phase 3: API結果由来の公報番号で形式不正を {len(heavy_invalid_samples)} 件除外しました。"
            )
        if pubs:
            progress.progress(25, text="Phase 3: 詳細フィールド取得中...")
            try:
                heavy_docs, bad_heavy = fetch_publication_docs_tolerant(pubs, FIELDS_REQ_HEAVY, api_key)
                if bad_heavy:
                    st.warning(
                        f"Phase 3: API 400要因の公報番号を {len(bad_heavy)} 件スキップしました。"
                    )
            except requests.HTTPError as e:
                status = getattr(e.response, "status_code", None)
                if status == 400:
                    # 念のため入力由来の公報番号で再実行（不正値混入時のフォールバック）
                    st.warning("Phase 3: 400発生のため、入力ファイルの公報番号で再試行します。")
                    heavy_docs, bad_heavy_fallback = fetch_publication_docs_tolerant(pub_numbers, FIELDS_REQ_HEAVY, api_key)
                    if bad_heavy_fallback:
                        st.warning(
                            f"Phase 3(再試行): API 400要因の公報番号を {len(bad_heavy_fallback)} 件スキップしました。"
                        )
                else:
                    raise
            patent_core.merge_heavy_fields(merged_docs, heavy_docs)

            # HEAVY取得で一部取りこぼしが起きる場合があるため、欠損行のみ再照会する
            recovery_stats = _recover_heavy_fields_if_needed(merged_docs, api_key)
            if recovery_stats["targeted"] > 0:
                st.info(
                    "Phase 3: 欠損が疑われる公報を再照会しました "
                    f"(対象={recovery_stats['targeted']}件, 取得doc={recovery_stats['retried_docs']}件)"
                )
            if recovery_stats["unresolved"] > 0:
                st.warning(
                    "Phase 3: 再照会後も主要項目が空の公報が "
                    f"{recovery_stats['unresolved']} 件あります（元データ未収録の可能性あり）。"
                )
    progress.progress(40, text="Phase 3 完了")

    # Phase 4 Claims
    guids = list(OrderedDict.fromkeys(
        str(d.get("GUID", "")).strip()
        for d in merged_docs
        if str(d.get("GUID", "")).strip()
    ))
    if include_claims and guids:
        progress.progress(45, text=f"Phase 4: クレーム取得中 ({len(guids)} 件)...")
        claims_map = patent_core.fetch_claims_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            rec = claims_map.get(g)
            if rec:
                d["_CLAIMS"]              = patent_core.normalize_claim_text(rec.get("CLAIMS", ""))
                d["_INDEPENDENT_CLAIMS"]  = patent_core.normalize_claim_text(rec.get("INDEPENDENT_CLAIMS", ""))
                d["_FIRST_CLAIM"]         = patent_core.normalize_claim_text(rec.get("FIRST_CLAIM", ""))
    else:
        progress.progress(65, text="Phase 4 スキップ")

    # Phase 5 Abstracts
    if include_author_abstract and guids:
        progress.progress(66, text="Phase 5: 抄録取得中...")
        author_abstract_map = patent_core.fetch_author_abstracts_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            d["_AUTHOR_ABSTRACT"] = author_abstract_map.get(g, "")

    if include_dwpi_abstract and guids:
        progress.progress(70, text="Phase 5: DWPI 抄録取得中...")
        abstract_map = patent_core.fetch_abstracts_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            rec = abstract_map.get(g)
            if rec:
                d["_ABST_NOVELTY"]   = rec.get("NOVELTY", "")
                d["_ABST_ADVANTAGE"] = rec.get("ADVANTAGE", "")
                d["_ABST_USE"]       = rec.get("USE", "")
    elif not include_author_abstract:
        progress.progress(75, text="Phase 5 スキップ")

    # Phase 6 Priorities
    if need_priorities and guids:
        progress.progress(76, text="Phase 6: 優先権情報取得中...")
        priorities_map = patent_core.fetch_priorities_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            d["_PRIORITIES"] = priorities_map.get(g, "")
    else:
        progress.progress(76, text="Phase 6 スキップ")

    # Phase 7 Titles
    if need_title and guids:
        progress.progress(77, text="Phase 7: タイトル取得中...")
        titles_map = fetch_titles_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            d["_TITLE"] = titles_map.get(g, "")
    else:
        progress.progress(77, text="Phase 7 スキップ")

    # Phase 8 Assignee codes (DWPI_ASSIGNEES.CODE)
    if need_assignee_codes and guids:
        progress.progress(78, text="Phase 8: 出願人コード取得中...")
        assignee_code_map = fetch_assignee_codes_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            # 出願人コードは Document API(DWPI_ASSIGNEES.CODE) を採用
            d["_ASSIGNEE_CODE_CANDIDATES"] = assignee_code_map.get(g, [])
    else:
        progress.progress(78, text="Phase 8 スキップ")

    # Phase 9 Application Number map
    app_map = {}
    if need_appnum:
        progress.progress(80, text="Phase 9: 出願番号マップ構築中...")
        app_numbers = list(OrderedDict.fromkeys(
            str(d.get("APPLICATION_NUMBER", "")).strip()
            for d in merged_docs
            if str(d.get("APPLICATION_NUMBER", "")).strip()
        ))
        app_map = patent_core.build_appnum_to_pub_map(app_numbers, api_key)
    progress.progress(88, text="Phase 9 完了")

    # Phase 10 DWPI family
    fam_map = {}
    if need_family:
        progress.progress(89, text="Phase 10: DWPIファミリー取得中...")
        acc_list = list(OrderedDict.fromkeys(
            str(d.get("DWPI_ACCESSION_NUMBER", "")).strip()
            for d in merged_docs
            if str(d.get("DWPI_ACCESSION_NUMBER", "")).strip()
        ))
        fam_map = patent_core.build_acc_to_dwpi_family_map(
            acc_list,
            api_key,
            family_countries=normalized_family_countries,
        )
    progress.progress(97, text="Phase 10 完了")

    # Phase 10.5: KR 登録補完（公開日・出願日・出願人・発明者・特許分類）
    if bool(api_target_fields & {"公開日", "出願日", "出願人/権利者", "発明者", "特許分類"}):
        progress.progress(98, text="Phase 10.5: KR 登録補完中...")
        _supplement_kr_registered_in_merged(merged_docs, api_key)

    # Phase 10.6: DSI 最終補完
    if need_dsi:
        progress.progress(99, text="Phase 10.6: DSI 補完中...")
        _supplement_dsi_for_merged_docs(merged_docs, api_key)

    # Phase 11 Build output rows
    rows = patent_core.build_output_rows(merged_docs, app_map, fam_map)
    _supplement_kr_registered_in_rows(rows, family_countries=normalized_family_countries)
    rows = dedupe_rows_by_pubnum(rows)
    rows = append_missing_input_pub_rows(rows, pub_numbers)
    rows = reorder_rows_by_input_pubnums(rows, pub_numbers)
    progress.progress(100, text=f"完了: {len(rows)} 行を生成しました")
    progress.empty()
    return rows
