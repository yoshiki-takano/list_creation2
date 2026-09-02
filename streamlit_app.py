# -*- coding: utf-8 -*-
"""
Streamlit フロントエンド
  - Excel / CSV を読み込み、"公報番号" または "Publication Number" 列を
    PUBLICATION_NUMBER のキーとして Clarivate Patents API に問い合わせる
  - 結果を画面に表示し、CSV ダウンロードボタンを提供する
"""

import io
import os
import sys
import re
import time
import hashlib
import logging
import tempfile
import importlib.util
import zipfile
import xml.etree.ElementTree as ET
import requests
import streamlit as st
from streamlit import column_config
import pandas as pd
import xlsxwriter

logger = logging.getLogger(__name__)

# ================================================================
# test-get-some-values.py の処理関数を再利用
# (ファイル名にハイフンが含まれるため importlib 経由でロード)
# ================================================================
_here = os.path.dirname(os.path.abspath(__file__))
_mod_path = os.path.join(_here, "test-get-some-values.py")
_spec = importlib.util.spec_from_file_location("test_get_some_values", _mod_path)
_mod = importlib.util.module_from_spec(_spec)
sys.modules["test_get_some_values"] = _mod
_spec.loader.exec_module(_mod)

_pub_link_mod_path = os.path.join(_here, "extract_pub_links_from_excel.py")
_pub_link_spec = importlib.util.spec_from_file_location("extract_pub_links_from_excel", _pub_link_mod_path)
_pub_link_mod = importlib.util.module_from_spec(_pub_link_spec)
sys.modules["extract_pub_links_from_excel"] = _pub_link_mod
_pub_link_spec.loader.exec_module(_pub_link_mod)

# Pylance の reportMissingImports 回避のため、動的ロード済みモジュールから参照を束縛する
OUTPUT_FIELDS = _mod.OUTPUT_FIELDS
API_KEY_ENV = _mod.API_KEY_ENV
FIELDS_REQ_HEAVY = _mod.FIELDS_REQ_HEAVY
fetch_by_in = _mod.fetch_by_in
aggregate_docs = _mod.aggregate_docs
merge_heavy_fields = _mod.merge_heavy_fields
fetch_claims_by_guid = _mod.fetch_claims_by_guid
fetch_abstracts_by_guid = _mod.fetch_abstracts_by_guid
fetch_author_abstracts_by_guid = _mod.fetch_author_abstracts_by_guid
fetch_priorities_by_guid = _mod.fetch_priorities_by_guid
build_appnum_to_pub_map = _mod.build_appnum_to_pub_map
build_acc_to_dwpi_family_map = _mod.build_acc_to_dwpi_family_map
build_output_rows = _mod.build_output_rows
normalize_claim_text = _mod.normalize_claim_text
from collections import OrderedDict


# Phase 1: patents/search で取得する最小項目
# GUID取得を主目的にしつつ、未返却判定のため PUBLICATION_NUMBER は保持する。
PHASE1_SEARCH_FIELDS = [
    "PUBLICATION_NUMBER",
    "GUID",
]

# Phase 1 追補: patents/search を GUID 指定で再照会して取得する項目
PHASE1_SEARCH_BY_GUID_FIELDS = [
    "GUID",
    "PUBLICATION_DATE",
    "APPLICATION_DATE",
    "DSI_STRENGTH_INDEX",
]

# GUID検索で埋まらない場合の補助: APPLICATION_NUMBER で search 取得
PHASE1_SEARCH_BY_APP_FIELDS = [
    "APPLICATION_NUMBER",
    "PUBLICATION_NUMBER",
    "PUBLICATION_DATE",
    "APPLICATION_DATE",
    "DSI_STRENGTH_INDEX",
]

# 公報番号ベース補完（get_dsi.py と同系統の検索）
PHASE1_SEARCH_BY_PUB_FIELDS = [
    "PUBLICATION_NUMBER",
    "DSI_STRENGTH_INDEX",
]

# Phase 1 補完: patents/document/json で GUID から取得する項目
PHASE1_DOC_FIELDS = [
    "GUID",
    "DWPI_ACCESSION_NUMBER",
    "PUBLICATION_NUMBER",
    "DEAD_ALIVE_STATUS",
    "APPLICATION_NUMBER",
    "GRANT_DATE",
    "DWPI_TITLE",
]


# Clarivate 検索に投げる PUBLICATION_NUMBER の簡易バリデーション
_PUBNUM_RE = re.compile(r"^[A-Z]{2}[0-9A-Z]+$")

DEFAULT_FAMILY_COUNTRIES = ["JP", "US", "EP", "CN", "KR"]
FAMILY_COUNTRY_OPTIONS = [
    "JP", "US", "EP", "CN", "KR", "WO", "DE", "FR", "GB", "CA", "AU", "TW", "IN", "BR",
]

DISPLAY_TO_OUTPUT_FIELD = {
    "DWPIファミリーメンバー": "DWPIファミリ",
    "五庁有効ファミリー": "五庁有効ファミリ",
    "五庁失効ファミリー": "五庁失効ファミリ",
    "その他ファミリー": "その他ファミリ",
    "その他": "OTHER",
}

REQUIRED_FIELDS_DISPLAY = [
    "国コード",
    "ファミリ番号",
    "PDFリンク",
    "公報番号",
    "公開日",
    "ステータス",
    "出願人/権利者",
    "タイトル",
    "公開番号",
    "登録番号",
    "出願日",
    "出願番号",
    "優先権情報",
    "特許分類",
    "五庁有効ファミリ",
    "五庁失効ファミリ",
    "その他ファミリ",
]

FIELD_ORDER_DISPLAY = [
    "国コード",
    "ファミリ番号",
    "PDFリンク",
    "公報番号",
    "分類コード",
    "ランク",
    "その他",
    "MEMO1",
    "MEMO2",
    "公開日",
    "ステータス",
    "出願人/権利者",
    "出願人コード",
    "タイトル",
    "DWPIタイトル",
    "発明者",
    "公開番号",
    "登録番号",
    "登録日",
    "出願日",
    "出願番号",
    "優先権情報",
    "特許分類",
    "DWPIファミリ",
    "五庁有効ファミリ",
    "五庁失効ファミリ",
    "その他ファミリ",
    "DSI index",
    "抄録",
    "DWPI抄録（新規性）",
    "DWPI抄録（優位性）",
    "DWPI抄録（用途）",
    "請求項1",
    "独立請求項",
    "全請求項",
]

OPTIONAL_FIELD_DEFAULTS = {
    "分類コード": True,
    "ランク": True,
    "その他": False,
    "MEMO1": False,
    "MEMO2": False,
    "発明者": False,
    "出願人コード": False,
    "登録日": False,
    "DWPIタイトル": False,
    "DWPIファミリ": False,
    "抄録": False,
    "DWPI抄録（新規性）": False,
    "DWPI抄録（優位性）": False,
    "DWPI抄録（用途）": False,
    "DSI index": False,
    "請求項1": False,
    "独立請求項": False,
    "全請求項": False,
}

DISABLED_OPTIONAL_FIELDS: set[str] = set()

# 単票（1公報=1リクエスト）再取得の上限。レート制限と長時間ブロックを避ける。
SINGLE_RETRY_LIMIT = 50

OPTIONAL_CHECKBOX_LABELS = {
    "分類コード": "分類コード (CODE)",
    "ランク": "ランク (RANK)",
    "その他": "OTHER",
}

INPUT_ONLY_FIELDS = {"分類コード", "ランク", "その他", "OTHER", "PDFリンク", "MEMO1", "MEMO2"}

FAMILY_OUTPUT_FIELDS = {"DWPIファミリ", "五庁有効ファミリ", "五庁失効ファミリ", "その他ファミリ"}
HEAVY_OUTPUT_FIELDS = {"特許分類", "出願人/権利者", "出願人コード", "発明者"}
PHASE1_BASE_OUTPUT_FIELDS = {
    "国コード",
    "公報番号",
    "公開日",
    "ステータス",
    "出願番号",
    "出願日",
    "登録日",
    "ファミリ番号",
    "DWPIタイトル",
    "公開番号",
    "登録番号",
    "DSI index",
}
PHASE1_DOC_DEPENDENT_FIELDS = {"ステータス", "出願番号", "登録日", "ファミリ番号", "DWPIタイトル", "公開番号", "登録番号"}
GUID_DEPENDENT_OUTPUT_FIELDS = {
    "請求項1",
    "独立請求項",
    "全請求項",
    "抄録",
    "DWPI抄録（新規性）",
    "DWPI抄録（優位性）",
    "DWPI抄録（用途）",
    "優先権情報",
    "タイトル",
    "出願人コード",
    "DWPIタイトル",
} | HEAVY_OUTPUT_FIELDS | FAMILY_OUTPUT_FIELDS | PHASE1_DOC_DEPENDENT_FIELDS

INPUT_FIELD_CANDIDATES = {
    "国コード": ["国コード", "国名コード", "COUNTRY", "COUNTRY_CODE"],
    "ファミリ番号": ["ファミリ番号", "ファミリー番号", "DWPI アクセッション番号", "DWPI_ACCESSION_NUMBER", "FAMILY_NUMBER"],
    "公報番号": ["公報番号", "PUBLICATION NUMBER", "PUBLICATION_NUMBER"],
    "分類コード": ["分類コード", "CODE"],
    "ランク": ["ランク", "RANK"],
    # "その他": ["その他", "OTHER"],
    "OTHER": ["OTHER"],
    "MEMO1": ["MEMO1", "MEMO 1"],
    "MEMO2": ["MEMO2", "MEMO 2"],
    "PDFリンク": ["PDFリンク", "PDF コピー", "PDF copy"],
    "公開日": ["公開日", "公報発行日","PUBLICATION_DATE"],
    "ステータス": ["ステータス", "無効/有効", "STATUS", "DEAD_ALIVE_STATUS"],
    "出願人/権利者": ["出願人/権利者", "譲受人/出願人","ASSIGNEE_NAME", "ASSIGNEE"],
    "タイトル": ["タイトル", "タイトル (英語)","TITLE", "TITLES.TEXT"],
    "DWPIタイトル": ["タイトル - DWPI", "Title - DWPI"],
    "出願人コード": ["出願人コード", "ASSIGNEE_CODE"],
    "発明者": ["発明者", "INVENTOR", "INVENTOR_NAME"],
    "公開番号": ["公開番号"],
    "登録番号": ["登録番号"],
    "登録日": ["登録日", "GRANT_DATE"],
    "出願日": ["出願日", "APPLICATION_DATE"],
    "出願番号": ["出願番号", "APPLICATION_NUMBER"],
    "特許分類": ["特許分類", "PATENT_CLASSIFICATION"],
    "DWPIファミリ": ["DWPIファミリ", "DWPIファミリーメンバー", "DWPI ファミリーメンバー","DWPI_FAMILY_MEMBER"],
    "五庁有効ファミリ": ["五庁有効ファミリ", "五庁有効ファミリー"],
    "五庁失効ファミリ": ["五庁失効ファミリ", "五庁失効ファミリー"],
    "その他ファミリ": ["その他ファミリ", "その他ファミリー"],
    "DSI index": ["DSI index", "DSI_INDEX", "DSI_STRENGTH_INDEX"],
    "DWPI抄録（新規性）": ["DWPI抄録（新規性）", "抄録 - DWPI 新規性", "DWPI_ABSTRACT_NOVELTY"],
    "DWPI抄録（優位性）": ["DWPI抄録（優位性）", "抄録 - DWPI 優位性","DWPI_ABSTRACT_ADVANTAGE"],
    "DWPI抄録（用途）": ["DWPI抄録（用途）", "抄録 - DWPI 用途","DWPI_ABSTRACT_USE"],
    "抄録": ["抄録 (英語)"],
    "請求項1": ["請求項1", "FIRST_CLAIM"],
    "独立請求項": ["独立請求項", "INDEPENDENT_CLAIMS"],
    "全請求項": ["全請求項", "請求項 (英語)", "CLAIMS"],
}


def _to_output_field(display_name: str) -> str:
    return DISPLAY_TO_OUTPUT_FIELD.get(display_name, display_name)


def _normalize_family_countries(countries: list[str]) -> list[str]:
    cleaned = [str(c).strip().upper() for c in countries if str(c).strip()]
    return list(OrderedDict.fromkeys(cleaned))


def _build_family_output_labels(selected_countries: list[str]) -> dict[str, str]:
    selected = _normalize_family_countries(selected_countries)
    default = DEFAULT_FAMILY_COUNTRIES
    if selected == default:
        return {
            "五庁有効ファミリ": "五庁有効ファミリ",
            "五庁失効ファミリ": "五庁失効ファミリ",
            "その他ファミリ": "その他ファミリ",
        }

    selected_label = ", ".join(selected)
    return {
        "五庁有効ファミリ": f"{selected_label}有効ファミリ",
        "五庁失効ファミリ": f"{selected_label}失効ファミリ",
        "その他ファミリ": "その他ファミリ",
    }


def _is_api_fetched_field(display_name: str) -> bool:
    """UI上でマーカー付与対象の項目かを返す。"""
    marked_fields = {
        "分類コード",
        "ランク",
        "その他",
        "MEMO1",
        "MEMO2",
        "特許分類",
        "出願人コード",
        "発明者",
        "登録日",
        "DSI index",
        "ステータス",
        "公開番号",
        "登録番号",
        "優先権情報",
        "五庁有効ファミリ",
        "五庁失効ファミリ",
        "その他ファミリ",
        "請求項1",
        "独立請求項",
    }
    return display_name not in marked_fields


def _ui_label_with_marker(display_name: str, base_label: str | None = None) -> str:
    """UI表示名に必要であれば * マーカーを付与する。"""
    label = display_name if base_label is None else base_label
    return f"{label}*" if _is_api_fetched_field(display_name) else label


def _norm_col_name(name: str) -> str:
    s = str(name).strip().upper()
    return re.sub(r"[\s_]+", "", s)


def _to_text_keep_zero(value) -> str:
    """None は空文字にし、0 は "0" として保持する。"""
    if value is None:
        return ""
    return str(value).strip()


def _titles_to_text_list(value) -> list[str]:
    out: list[str] = []
    if value is None:
        return out
    if isinstance(value, str):
        s = value.strip()
        return [s] if s else []
    if isinstance(value, (list, tuple, set)):
        for x in value:
            out.extend(_titles_to_text_list(x))
        return out
    if isinstance(value, dict):
        for v in value.values():
            out.extend(_titles_to_text_list(v))
        return out
    s = str(value).strip()
    return [s] if s else []


def _pick_title_lang(node, lang_preferred: str = "en") -> list[str]:
    if node is None:
        return []
    if isinstance(node, dict):
        if lang_preferred in node:
            vals = _titles_to_text_list(node.get(lang_preferred))
            if vals:
                return vals
        out: list[str] = []
        for v in node.values():
            out.extend(_titles_to_text_list(v))
        return out
    return _titles_to_text_list(node)


def _format_title_by_priority(titles_value, title_first_value) -> str:
    """採用順: TITLES.TEXT > orig.en > mat.en > docdb.en > native.en"""
    candidates: list[str] = []
    candidates.extend(_titles_to_text_list(title_first_value))

    if isinstance(titles_value, dict):
        for key in ("orig", "mat", "docdb", "native"):
            if key in titles_value:
                candidates.extend(_pick_title_lang(titles_value.get(key), lang_preferred="en"))
    else:
        candidates.extend(_titles_to_text_list(titles_value))

    uniq = list(OrderedDict.fromkeys([c for c in candidates if c]))
    return uniq[0] if uniq else ""


def fetch_titles_by_guid(guids: list[str], api_key: str) -> dict[str, str]:
    """Streamlit 側のタイトル取得（採用順をUI要件に合わせる）。"""
    guids = list(OrderedDict.fromkeys(
        str(g).strip()
        for g in guids
        if str(g).strip()
    ))
    if not guids:
        return {}

    doc_api_url = getattr(_mod, "DOC_API_URL", "https://api.clarivate.com/patents/document/json/")
    doc_batch_size = int(getattr(_mod, "DOC_BATCH_SIZE", 40))
    timeout = getattr(_mod, "TIMEOUT", (10, 60))
    hdr = {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    out: dict[str, str] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, doc_batch_size):
            chunk = guids[i:i + doc_batch_size]
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "TITLES", "TITLES.TEXT"],
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    r = s.post(doc_api_url, headers=hdr, json=payload, timeout=timeout)
                    r.raise_for_status()
                    j = r.json()
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        res = {}
                    for guid_key, rec in res.items():
                        if not isinstance(rec, dict):
                            rec = {}
                        titles_raw = rec.get("TITLES")
                        titles_text_raw = rec.get("TITLES.TEXT")
                        if titles_raw is None and titles_text_raw is not None:
                            titles_raw = titles_text_raw
                        out[str(guid_key)] = _format_title_by_priority(titles_raw, titles_text_raw)
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    if (not retriable) or (a == attempts):
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                    else:
                        time.sleep(delay)
                    delay *= 2
                except requests.RequestException:
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2
    return out


def _extract_dwpi_assignee_codes(value) -> list[str]:
    """DWPI_ASSIGNEES から CODE を順序保持で抽出する。"""
    codes: list[str] = []

    def _walk(node) -> None:
        if node is None:
            return
        if isinstance(node, dict):
            if "CODE" in node:
                c = str(node.get("CODE", "")).strip()
                if c:
                    codes.append(c)
            for v in node.values():
                _walk(v)
            return
        if isinstance(node, (list, tuple, set)):
            for x in node:
                _walk(x)
            return

    _walk(value)
    return list(OrderedDict.fromkeys(codes))


def fetch_assignee_codes_by_guid(guids: list[str], api_key: str) -> dict[str, list[str]]:
    """Document API から GUID ごとに DWPI_ASSIGNEES.CODE を取得する。"""
    guids = list(OrderedDict.fromkeys(
        str(g).strip()
        for g in guids
        if str(g).strip()
    ))
    if not guids:
        return {}

    doc_api_url = getattr(_mod, "DOC_API_URL", "https://api.clarivate.com/patents/document/json/")
    doc_batch_size = int(getattr(_mod, "DOC_BATCH_SIZE", 40))
    timeout = getattr(_mod, "TIMEOUT", (10, 60))
    hdr = {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    out: dict[str, list[str]] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, doc_batch_size):
            chunk = guids[i:i + doc_batch_size]
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "DWPI_ASSIGNEES"],
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    r = s.post(doc_api_url, headers=hdr, json=payload, timeout=timeout)
                    r.raise_for_status()
                    j = r.json()
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        res = {}
                    for guid_key, rec in res.items():
                        if not isinstance(rec, dict):
                            rec = {}
                        out[str(guid_key)] = _extract_dwpi_assignee_codes(rec.get("DWPI_ASSIGNEES"))
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    if (not retriable) or (a == attempts):
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                    else:
                        time.sleep(delay)
                    delay *= 2
                except requests.RequestException:
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2
    return out


def fetch_phase1_doc_fields_by_guid(
    guids: list[str],
    api_key: str,
    fields: list[str] | None = None,
) -> dict[str, dict]:
    """Document API から GUID ごとに Phase 1 補完項目を取得する。"""
    guids = list(OrderedDict.fromkeys(
        str(g).strip()
        for g in guids
        if str(g).strip()
    ))
    req_fields = list(OrderedDict.fromkeys(fields or PHASE1_DOC_FIELDS))
    if not req_fields:
        return {}
    if not guids:
        return {}

    doc_api_url = getattr(_mod, "DOC_API_URL", "https://api.clarivate.com/patents/document/json/")
    doc_batch_size = int(getattr(_mod, "DOC_BATCH_SIZE", 40))
    timeout = getattr(_mod, "TIMEOUT", (10, 60))
    hdr = {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    out: dict[str, dict] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, doc_batch_size):
            chunk = guids[i:i + doc_batch_size]
            payload = {
                "GUIDS": chunk,
                "FIELDS": req_fields,
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    r = s.post(doc_api_url, headers=hdr, json=payload, timeout=timeout)
                    r.raise_for_status()
                    j = r.json()
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        res = {}

                    for guid_key, rec in res.items():
                        if not isinstance(rec, dict):
                            rec = {}
                        out[str(guid_key)] = {
                            "DWPI_ACCESSION_NUMBER": str(rec.get("DWPI_ACCESSION_NUMBER", "") or "").strip(),
                            "PUBLICATION_NUMBER": str(rec.get("PUBLICATION_NUMBER", "") or "").strip(),
                            "DEAD_ALIVE_STATUS": str(rec.get("DEAD_ALIVE_STATUS", "") or "").strip(),
                            "APPLICATION_NUMBER": str(rec.get("APPLICATION_NUMBER", "") or "").strip(),
                            "GRANT_DATE": str(rec.get("GRANT_DATE", "") or "").strip(),
                            "DWPI_TITLE": str(rec.get("DWPI_TITLE", "") or "").strip(),
                        }
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    if (not retriable) or (a == attempts):
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                    else:
                        time.sleep(delay)
                    delay *= 2
                except requests.RequestException:
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2

    return out


def _search_docs_with_basic_in_fallback(
    field_name: str,
    values: list[str],
    fields: list[str],
    api_key: str,
    timeout=None,
) -> list[dict]:
    """BASIC IN 検索を array→string の順で試行し、必要時にページングする。"""
    values = [str(v).strip() for v in values if str(v).strip()]
    if not values:
        return []

    api_url = getattr(_mod, "API_URL", "https://api.clarivate.com/patents/search")
    if timeout is None:
        timeout = getattr(_mod, "TIMEOUT", 60)
    batch_size = int(getattr(_mod, "BATCH_SIZE", 80))
    page_limit = 1000
    headers = {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    out: list[dict] = []

    def _post_with_retry(session: requests.Session, payload: dict) -> dict:
        attempts, delay = 3, 1.0
        for a in range(1, attempts + 1):
            try:
                r = session.post(api_url, headers=headers, json=payload, timeout=timeout)
                r.raise_for_status()
                return r.json()
            except requests.HTTPError as e:
                status = getattr(e.response, "status_code", None)
                retriable = status in (408, 429, 500, 502, 503, 504)
                if (not retriable) or (a == attempts):
                    raise
                if status == 429:
                    ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                    wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                    time.sleep(wait)
                else:
                    time.sleep(delay)
                delay *= 2
            except requests.RequestException:
                if a == attempts:
                    raise
                time.sleep(delay)
                delay *= 2
        return {}

    def _fetch_chunk(session: requests.Session, chunk: list[str], value_as_string: bool) -> list[dict]:
        got: list[dict] = []
        offset = 0
        while True:
            payload = {
                "QUERY": [{
                    "ALG": "BASIC",
                    "FIELD": field_name,
                    "OP": "IN",
                    "VALUE": ",".join(chunk) if value_as_string else chunk,
                }],
                "FIELDS": fields,
                "LIMIT": page_limit,
                "OFFSET": offset,
            }
            j = _post_with_retry(session, payload)
            docs = j.get("result", [])
            if not isinstance(docs, list):
                break
            got.extend(docs)
            if len(docs) < page_limit:
                break
            offset += page_limit
        return got

    with requests.Session() as s:
        for i in range(0, len(values), batch_size):
            chunk = values[i:i + batch_size]
            docs = _fetch_chunk(s, chunk, value_as_string=False)
            if not docs:
                docs = _fetch_chunk(s, chunk, value_as_string=True)
            out.extend(docs)

    return out


def _search_guid_docs_with_string_fallback(guids: list[str], fields: list[str], api_key: str) -> list[dict]:
    """GUID検索で BASIC IN(array) が0件のとき BASIC IN(string) へフォールバックする。"""
    return _search_docs_with_basic_in_fallback("GUID", guids, fields, api_key)


def _search_docs_with_basic_in_fallback_tolerant(
    field_name: str,
    values: list[str],
    fields: list[str],
    api_key: str,
    split_size: int = 80,
    timeout=None,
) -> tuple[list[dict], list[str]]:
    """BASIC IN検索で一部の値が失敗しても、問題値を隔離して処理継続する。"""
    cleaned = [str(v).strip() for v in values if str(v).strip()]
    if not cleaned:
        return [], []

    docs: list[dict] = []
    bad_values: list[str] = []

    def _fetch_chunk(chunk: list[str]) -> None:
        if not chunk:
            return
        try:
            docs.extend(_search_docs_with_basic_in_fallback(field_name, chunk, fields, api_key, timeout=timeout))
            return
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            # 4xx/5xx のうち再試行後も失敗したチャンクは分割して隔離する。
            # 特に 504 は一時的負荷やサイズ依存の失敗があるため、分割で救えるケースがある。
            if status not in (400, 408, 429, 500, 502, 503, 504):
                raise
            if len(chunk) == 1:
                bad_values.append(chunk[0])
                return
            mid = len(chunk) // 2
            _fetch_chunk(chunk[:mid])
            _fetch_chunk(chunk[mid:])
        except requests.RequestException:
            # HTTPステータスが取れない通信系失敗も、分割で継続を試みる。
            if len(chunk) == 1:
                bad_values.append(chunk[0])
                return
            mid = len(chunk) // 2
            _fetch_chunk(chunk[:mid])
            _fetch_chunk(chunk[mid:])

    step = max(1, int(split_size))
    for i in range(0, len(cleaned), step):
        _fetch_chunk(cleaned[i:i + step])

    bad_values = list(OrderedDict.fromkeys(bad_values))
    return docs, bad_values


def fetch_phase1_search_fields_by_guid(guids: list[str], api_key: str) -> dict[str, dict]:
    """patents/search を GUID で再照会し、Phase 1 の search専用項目を取得する。"""
    guids = list(OrderedDict.fromkeys(
        str(g).strip()
        for g in guids
        if str(g).strip()
    ))
    if not guids:
        return {}

    docs, bad_guids = _search_docs_with_basic_in_fallback_tolerant(
        "GUID",
        guids,
        PHASE1_SEARCH_BY_GUID_FIELDS,
        api_key,
    )
    if bad_guids:
        st.warning(
            f"Phase 1: GUID 補完検索で 400 要因のGUIDを {len(bad_guids)} 件スキップしました。"
        )

    out: dict[str, dict] = {}
    for d in docs:
        g = str(d.get("GUID", "") or "").strip()
        if not g:
            continue
        out[g] = {
            "PUBLICATION_DATE": str(d.get("PUBLICATION_DATE", "") or "").strip(),
            "APPLICATION_DATE": str(d.get("APPLICATION_DATE", "") or "").strip(),
            "DSI_STRENGTH_INDEX": _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
        }
    return out


def fetch_phase1_search_fields_by_application_number(app_numbers: list[str], api_key: str) -> dict[str, dict]:
    """patents/search を APPLICATION_NUMBER で照会し、日付/DSI を取得する。"""
    app_numbers = list(OrderedDict.fromkeys(
        str(a).strip()
        for a in app_numbers
        if str(a).strip()
    ))
    if not app_numbers:
        return {}

    docs, bad_app = _search_docs_with_basic_in_fallback_tolerant(
        "APPLICATION_NUMBER",
        app_numbers,
        PHASE1_SEARCH_BY_APP_FIELDS,
        api_key,
    )
    if bad_app:
        st.warning(
            f"Phase 1: APPLICATION_NUMBER 検索で 400 要因の値を {len(bad_app)} 件スキップしました。"
        )
    out: dict[str, dict] = {}
    for d in docs:
        app_no = str(d.get("APPLICATION_NUMBER", "") or "").strip()
        pub_no = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        key = pub_no or app_no
        if not key:
            continue
        out[key] = {
            "PUBLICATION_DATE": str(d.get("PUBLICATION_DATE", "") or "").strip(),
            "APPLICATION_DATE": str(d.get("APPLICATION_DATE", "") or "").strip(),
            "DSI_STRENGTH_INDEX": _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
        }
    return out


def fetch_phase1_search_fields_by_publication_number(pub_numbers: list[str], api_key: str) -> dict[str, dict]:
    """patents/search を PUBLICATION_NUMBER で照会し、日付/DSI を取得する。"""
    pub_numbers = list(OrderedDict.fromkeys(
        str(p).strip().upper()
        for p in pub_numbers
        if str(p).strip()
    ))
    if not pub_numbers:
        return {}

    docs, bad_pub = _search_docs_with_basic_in_fallback_tolerant(
        "PUBLICATION_NUMBER",
        pub_numbers,
        PHASE1_SEARCH_BY_PUB_FIELDS,
        api_key,
    )
    if bad_pub:
        st.warning(
            f"Phase 1: PUBLICATION_NUMBER 補完検索で 400 要因の値を {len(bad_pub)} 件スキップしました。"
        )
    out: dict[str, dict] = {}
    for d in docs:
        pub_no = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        if not pub_no:
            continue
        out[pub_no] = {
            "PUBLICATION_DATE": str(d.get("PUBLICATION_DATE", "") or "").strip(),
            "APPLICATION_DATE": str(d.get("APPLICATION_DATE", "") or "").strip(),
            "DSI_STRENGTH_INDEX": _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
        }
    return out


def _build_input_record_map(df: pd.DataFrame, publication_col: str) -> dict[str, dict]:
    """入力行を公報番号単位にマップする（同一公報番号は先勝ち）。"""
    record_map: dict[str, dict] = {}
    for _, row in df.iterrows():
        pubs, _ = _extract_publication_numbers(pd.Series([row.get(publication_col)]))
        if not pubs:
            continue
        row_dict = row.to_dict()
        for pub in pubs:
            if pub not in record_map:
                record_map[pub] = row_dict
    return record_map


def _resolve_input_columns(df: pd.DataFrame, target_fields: list[str]) -> dict[str, str]:
    """出力項目ごとに、入力ファイルの対応列名を解決する。"""
    norm_idx = {_norm_col_name(c): c for c in df.columns}
    resolved: dict[str, str] = {}
    for field in target_fields:
        candidates = INPUT_FIELD_CANDIDATES.get(field, [field])
        for c in candidates:
            actual = norm_idx.get(_norm_col_name(c))
            if actual:
                resolved[field] = actual
                break
    return resolved


def _compute_api_target_fields(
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


def _build_phase1_search_by_guid_fields(api_target_fields: set[str]) -> list[str]:
    fields = ["GUID"]
    if "公開日" in api_target_fields:
        fields.append("PUBLICATION_DATE")
    if "出願日" in api_target_fields:
        fields.append("APPLICATION_DATE")
    if "DSI index" in api_target_fields:
        fields.append("DSI_STRENGTH_INDEX")
    return fields


def _build_phase1_search_by_app_fields(api_target_fields: set[str]) -> list[str]:
    fields = ["APPLICATION_NUMBER", "PUBLICATION_NUMBER"]
    if "公開日" in api_target_fields:
        fields.append("PUBLICATION_DATE")
    if "出願日" in api_target_fields:
        fields.append("APPLICATION_DATE")
    if "DSI index" in api_target_fields:
        fields.append("DSI_STRENGTH_INDEX")
    return list(OrderedDict.fromkeys(fields))


def _build_phase1_search_by_pub_fields(api_target_fields: set[str]) -> list[str]:
    fields = ["PUBLICATION_NUMBER"]
    if "DSI index" in api_target_fields:
        fields.append("DSI_STRENGTH_INDEX")
    return fields


def _build_phase1_doc_fields(api_target_fields: set[str]) -> list[str]:
    fields = ["GUID"]
    if (FAMILY_OUTPUT_FIELDS & api_target_fields) or ("ファミリ番号" in api_target_fields):
        fields.append("DWPI_ACCESSION_NUMBER")
    if PHASE1_DOC_DEPENDENT_FIELDS & api_target_fields:
        fields.append("PUBLICATION_NUMBER")
    if "ステータス" in api_target_fields:
        fields.append("DEAD_ALIVE_STATUS")
    if {"出願番号", "公開番号", "登録番号"} & api_target_fields:
        fields.append("APPLICATION_NUMBER")
    if "登録日" in api_target_fields:
        fields.append("GRANT_DATE")
    if "DWPIタイトル" in api_target_fields:
        fields.append("DWPI_TITLE")
    return list(OrderedDict.fromkeys(fields))


def _apply_input_overrides(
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
                row[field] = str(value).strip()
    return rows


def _reorder_rows_by_input_pubnums(rows: list[dict], input_pub_numbers: list[str]) -> list[dict]:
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


def _dedupe_rows_by_pubnum(rows: list[dict]) -> list[dict]:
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


def _append_missing_input_pub_rows(rows: list[dict], input_pub_numbers: list[str]) -> list[dict]:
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


def _fetch_publication_docs_tolerant(values: list[str], fields: list[str], api_key: str) -> tuple[list[dict], list[str]]:
    """PUBLICATION_NUMBER検索で400が混ざっても、問題値を隔離して処理継続する。"""
    docs: list[dict] = []
    bad_values: list[str] = []

    def _fetch_chunk(chunk: list[str]):
        if not chunk:
            return
        try:
            docs.extend(fetch_by_in("PUBLICATION_NUMBER", chunk, fields, api_key))
            return
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if status != 400:
                raise
            if len(chunk) == 1:
                bad_values.append(chunk[0])
                return
            mid = len(chunk) // 2
            _fetch_chunk(chunk[:mid])
            _fetch_chunk(chunk[mid:])

    # 大きすぎる再帰を避けるため、先に80件単位で分割してから隔離処理
    for i in range(0, len(values), 80):
        _fetch_chunk(values[i:i + 80])

    bad_values = list(OrderedDict.fromkeys(bad_values))
    return docs, bad_values


def _is_nonempty_text(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set)):
        return any(_is_nonempty_text(v) for v in value)
    return bool(str(value).strip())


def _doc_needs_heavy_recovery(doc: dict) -> bool:
    """重フィールド由来の主要3項目がすべて空なら再取得対象とみなす。"""
    pub = str(doc.get("PUBLICATION_NUMBER", "")).strip()
    if not pub:
        return False

    has_assignee = _is_nonempty_text(doc.get("_ASSIGNEE_CANDIDATES"))
    has_inventor = _is_nonempty_text(doc.get("_INVENTOR_CANDIDATES"))
    has_classification = _is_nonempty_text(doc.get("CPC_CURRENT")) or _is_nonempty_text(doc.get("JP_CLASS_FI_CODE"))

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
    docs_retry, _ = _fetch_publication_docs_tolerant(targets, FIELDS_REQ_HEAVY, api_key)
    if docs_retry:
        merge_heavy_fields(merged_docs, docs_retry)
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
        one_docs, _ = _fetch_publication_docs_tolerant([pub], FIELDS_REQ_HEAVY, api_key)
        if one_docs:
            merge_heavy_fields(merged_docs, one_docs)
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


def _extract_publication_numbers(series: pd.Series) -> tuple[list[str], list[str]]:
    """
    入力列から公報番号を抽出して正規化する。
    - セル内に複数値がある場合（, ; | 改行）は分割
    - 前後空白・引用符を除去
    - 英数字以外を取り除いた結果で形式チェック
    戻り値: (valid_pub_numbers, invalid_samples)
    """
    valid: list[str] = []
    invalid: list[str] = []

    for raw_cell in series.dropna().astype(str):
        # xlsm で1セルに複数番号が入るケースを分解
        parts = re.split(r"[\n\r\t,;|]+", raw_cell)
        for p in parts:
            s0 = p.strip().strip('"').strip("'")
            if not s0:
                continue
            s = s0.upper()
            # 全角空白などを除去
            s = re.sub(r"\s+", "", s)
            # 余計な記号を除去（例: JP2005135453A. / [JP2005...]）
            s = re.sub(r"[^A-Z0-9]", "", s)

            if s and _PUBNUM_RE.fullmatch(s):
                valid.append(s)
            else:
                invalid.append(s0)

    # 順序保持で重複除去
    valid = list(OrderedDict.fromkeys(valid))
    invalid = list(OrderedDict.fromkeys(invalid))
    return valid, invalid


def _extract_pub_links_from_excel_bytes(
    file_bytes: bytes,
    file_name: str,
    source_df: pd.DataFrame,
    publication_col: str,
) -> dict[str, str]:
    """入力Excelの公報番号セルに埋め込まれたリンクを抽出して pub->url へ変換する。"""
    name_lower = str(file_name or "").lower()
    if not (name_lower.endswith(".xlsx") or name_lower.endswith(".xlsm")):
        return {}

    if publication_col not in source_df.columns:
        return {}

    allowed_pubnums, _ = _extract_publication_numbers(source_df[publication_col])
    allowed_set = set(allowed_pubnums)
    if not allowed_set:
        return {}

    tmp_path = None
    try:
        suffix = ".xlsm" if name_lower.endswith(".xlsm") else ".xlsx"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name

        rows = _pub_link_mod.extract_pub_links(tmp_path, sheet_name=None, header_row=1)
        out: dict[str, str] = {}
        for rec in rows:
            link = str(rec.get("公報番号リンク", "")).strip()
            if not link:
                continue
            pubs, _ = _extract_publication_numbers(pd.Series([rec.get("公報番号", "")]))
            for p in pubs:
                if p in allowed_set and p not in out:
                    out[p] = link
        return out
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


@st.cache_data(show_spinner=False)
def _load_input(file_bytes: bytes, file_name: str) -> dict:
    """アップロードファイルを解析する。UI描画に必要な件数等も戻り値に含める。"""
    result: dict = {
        "df": pd.DataFrame(),
        "columns": [],
        "target_col": None,
        "judgment_col": None,
        "pub_numbers": [],
        "invalid_samples": [],
        "pub_link_map": {},
        "total_count": 0,
        "filtered_count": 0,
        "link_error": "",
        "load_error": "",
    }

    try:
        name_lower = str(file_name or "").lower()
        buf = io.BytesIO(file_bytes)
        if name_lower.endswith(".csv"):
            df_in = pd.read_csv(buf, dtype=str)
        else:
            df_in = pd.read_excel(buf, dtype=str)
    except Exception as e:
        result["load_error"] = str(e)
        return result

    result["columns"] = list(df_in.columns)

    try:
        # 列名を正規化（前後空白除去・大文字化して比較）
        col_map = {c.strip(): c for c in df_in.columns}
        norm_cols = {k.upper(): v for k, v in col_map.items()}

        for candidate in ("公報番号", "PUBLICATION NUMBER", "PUBLICATION_NUMBER"):
            if candidate.upper() in norm_cols:
                result["target_col"] = norm_cols[candidate.upper()]
                break

        for candidate in ("JUDGMENT", "JUDGEMENT"):
            if candidate in norm_cols:
                result["judgment_col"] = norm_cols[candidate]
                break

        target_col = result["target_col"]
        if target_col is None:
            return result

        source_df = df_in
        result["total_count"] = len(source_df)
        judgment_col = result["judgment_col"]
        if judgment_col is not None:
            judgment_mask = (
                source_df[judgment_col]
                .fillna("")
                .astype(str)
                .str.strip()
                .str.lower()
                .eq("relevant")
            )
            result["filtered_count"] = int(judgment_mask.sum())
            source_df = source_df[judgment_mask].copy()

        pub_numbers, invalid_samples = _extract_publication_numbers(source_df[target_col])
        result["df"] = source_df
        result["pub_numbers"] = pub_numbers
        result["invalid_samples"] = invalid_samples
    except Exception as e:
        result["load_error"] = str(e)
        return result

    try:
        result["pub_link_map"] = _extract_pub_links_from_excel_bytes(
            file_bytes, file_name, source_df, target_col
        )
    except Exception as e:
        result["pub_link_map"] = {}
        result["link_error"] = str(e)

    return result


# ================================================================
# ページ設定
# ================================================================
st.set_page_config(
    page_title="Patent List Creator",
    page_icon="📄",
    layout="wide",
)
st.title("📄 Patent List Creator")


# ================================================================
# ① API キー入力
# ================================================================
st.sidebar.header("設定")
api_key_input = st.sidebar.text_input(
    "API Key",
    value=os.environ.get(API_KEY_ENV, ""),
    type="password",
    help=f"環境変数 {API_KEY_ENV} の値が自動入力されます",
)

selected_family_countries = st.sidebar.multiselect(
    "有効/失効ファミリ対象国",
    options=FAMILY_COUNTRY_OPTIONS,
    default=DEFAULT_FAMILY_COUNTRIES,
    help="デフォルトは五庁 (JP, US, EP, CN, KR)。選択した国で有効/失効ファミリを分類します。",
)
selected_family_countries = _normalize_family_countries(selected_family_countries)
if not selected_family_countries:
    st.sidebar.warning("対象国が未選択のため、デフォルト五庁を使用します。")
    selected_family_countries = DEFAULT_FAMILY_COUNTRIES.copy()

family_output_labels = _build_family_output_labels(selected_family_countries)


# ================================================================
# ② ファイルアップロード
# ================================================================
st.header("1. ファイルを選択")
uploaded = st.file_uploader(
    "Excel (.xlsx / .xlsm) または CSV (.csv) をアップロード",
    type=["xlsx", "xlsm", "csv"],
)

pub_numbers: list[str] = []
source_df = pd.DataFrame()
target_col = None

if uploaded is not None:
    loaded = _load_input(uploaded.getvalue(), uploaded.name)

    if loaded["load_error"]:
        st.error(f"ファイルの読み込みに失敗しました: {loaded['load_error']}")
    elif loaded["target_col"] is None:
        st.error(
            "「公報番号」または「Publication Number」列が見つかりません。"
            f"見つかった列: {loaded['columns']}"
        )
    else:
        source_df = loaded["df"]
        target_col = loaded["target_col"]
        pub_numbers = loaded["pub_numbers"]
        invalid_samples = loaded["invalid_samples"]
        input_pub_link_map = loaded["pub_link_map"]

        if loaded["judgment_col"] is not None:
            st.info(
                f"列「{loaded['judgment_col']}」で relevant の行のみ抽出: "
                f"{loaded['filtered_count']}/{loaded['total_count']} 行"
            )
            if loaded["filtered_count"] == 0:
                st.warning("relevant の行が0件のため、API照会対象がありません。")
        else:
            st.info("JUDGMENT/JUDGEMENT 列がないため、全行を対象にします。")

        st.success(
            f"列「{target_col}」から {len(pub_numbers)} 件の公報番号を読み込みました"
        )
        if loaded["link_error"]:
            st.warning(f"公報番号リンクの抽出に失敗しました（処理は継続）: {loaded['link_error']}")

        st.session_state["source_df"] = source_df.copy()
        st.session_state["target_col"] = target_col
        st.session_state["input_pub_link_map"] = input_pub_link_map
        if input_pub_link_map:
            st.info(f"公報番号リンクを {len(input_pub_link_map)} 件抽出しました")
        with st.expander("読み込んだ公報番号（先頭20件）"):
            st.write(pub_numbers[:20])
        if invalid_samples:
            st.warning(
                f"形式不正の値を {len(invalid_samples)} 件スキップしました。"
                "（先頭20件を表示）"
            )
            with st.expander("スキップした値（先頭20件）"):
                st.write(invalid_samples[:20])


# ================================================================
# ③ 取得項目設定
# ================================================================
st.header("2. 取得項目設定")

# チェックボックス操作のたびに再実行されないよう、設定と実行を1つのフォームにまとめる。
with st.form("field_settings"):
    selected_required_fields: list[str] = []
    with st.expander("必須項目", expanded=False):
        required_cols = st.columns(4)
        required_rows_per_col = 5
        for i, display_name in enumerate(REQUIRED_FIELDS_DISPLAY):
            col_idx = min(i // required_rows_per_col, 3)
            col = required_cols[col_idx]
            mapped_name = _to_output_field(display_name)
            label_base = family_output_labels.get(mapped_name, display_name)
            label = _ui_label_with_marker(mapped_name, label_base)
            key = f"req_{mapped_name}"
            checked = col.checkbox(
                label,
                value=True,
                key=key,
            )
            if checked:
                selected_required_fields.append(mapped_name)

    st.caption("オプション項目")
    optional_cols = st.columns(4)
    selected_optional_fields: list[str] = []
    optional_display_names = list(OPTIONAL_FIELD_DEFAULTS.keys())
    rows_per_col = 5
    for i, display_name in enumerate(optional_display_names):
        col_idx = min(i // rows_per_col, 3)
        col = optional_cols[col_idx]
        label_base = OPTIONAL_CHECKBOX_LABELS.get(display_name, display_name)
        label = _ui_label_with_marker(display_name, label_base)
        key = f"opt_{display_name}"
        is_disabled = display_name in DISABLED_OPTIONAL_FIELDS
        checked = col.checkbox(
            label,
            value=False if is_disabled else OPTIONAL_FIELD_DEFAULTS[display_name],
            key=key,
            disabled=is_disabled,
        )
        if checked and not is_disabled:
            selected_optional_fields.append(_to_output_field(display_name))

    use_input_priority = st.checkbox(
        "入力ファイルに同名列がある項目は、API値ではなく入力ファイル値を優先して使う",
        value=True,
        help="※ ON時は、入力列がある項目はAPI取得を行わず、入力値を採用します（空欄でもAPI補完しません）。",
    )

    st.subheader("3. 実行")
    run_btn = st.form_submit_button(
        "API 照会を開始",
        disabled=(not pub_numbers or not api_key_input),
        type="primary",
    )

selected_field_set = set(selected_required_fields) | set(selected_optional_fields)
selected_fields = [
    _to_output_field(display_name)
    for display_name in FIELD_ORDER_DISPLAY
    if _to_output_field(display_name) in selected_field_set
]

if not api_key_input:
    st.warning("API Key を入力してください（サイドバー）")
elif not pub_numbers:
    st.info("ファイルをアップロードして公報番号を読み込んでください")


# ================================================================
# KR 登録特有の補完処理
# ================================================================
def _is_kr_registered(pub: str) -> bool:
    """KR 登録公報（末尾が B + 数字）かを判定する。"""
    return bool(pub) and pub.startswith("KR") and bool(re.search(r"B\d+$", pub))


def _guid_last8_to_date(guid: str) -> str:
    """GUID から末尾8桁を取り出して YYYY-MM-DD へ変換する。失敗時は空文字。"""
    digits = re.sub(r"[^0-9]", "", guid)
    if len(digits) < 8:
        return ""
    tail = digits[-8:]
    try:
        y, m, dv = int(tail[:4]), int(tail[4:6]), int(tail[6:8])
        if 1900 <= y <= 2100 and 1 <= m <= 12 and 1 <= dv <= 31:
            return f"{y:04d}-{m:02d}-{dv:02d}"
    except ValueError:
        pass
    return ""


def _supplement_kr_registered_in_merged(merged_docs: list[dict], api_key: str) -> None:
    """KR 登録公報で空白フィールドを補完する（Phase 10.5）。

    Step 1: 公開日が空なら GUID 末尾8桁から生成。
    Step 2: 出願日・出願人・発明者・特許分類が空なら DWPI_ACCESSION_NUMBER 検索で補完。
            DWPI_ACCESSION_NUMBER が不在または検索失敗の場合は PUBLICATION_NUMBER 直接検索にフォールバック。
    """
    _split_assignee = getattr(_mod, "_split_assignee_items", lambda x: [x.strip()] if isinstance(x, str) else [])
    _split_inventor = getattr(_mod, "_split_inventor_items", lambda x: [x.strip()] if isinstance(x, str) else [])
    _norm_cpc = getattr(_mod, "normalize_cpc_cell", lambda x: str(x))

    def _safe_tolerant_search(field_name: str, vals: list[str]) -> tuple[list[dict], list[str]]:
        """KR補完用の安全検索。失敗時は警告して空結果を返し、処理全体は継続する。"""
        try:
            return _search_docs_with_basic_in_fallback_tolerant(
                field_name,
                vals,
                _DWPI_FIELDS,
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
        if not _is_kr_registered(pub):
            continue
        if str(d.get("PUBLICATION_DATE", "") or "").strip():
            continue
        guid = str(d.get("GUID", "") or "").strip()
        if not guid:
            continue
        date_str = _guid_last8_to_date(guid)
        if date_str:
            d["PUBLICATION_DATE"] = date_str

    # Step 2: DWPI_ACCESSION_NUMBER 検索で 出願日・出願人・発明者・特許分類 を補完
    _DWPI_FIELDS = [
        "DWPI_ACCESSION_NUMBER",
        "APPLICATION_NUMBER",
        "PUBLICATION_NUMBER",
        "APPLICATION_DATE",
        "ASSIGNEE_NAME",
        "INVENTOR_NAME",
        "CPC_CURRENT",
    ]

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
        if not _is_nonempty_text(doc.get("_ASSIGNEE_CANDIDATES")):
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
        if not _is_nonempty_text(doc.get("_INVENTOR_CANDIDATES")):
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
        if not _is_kr_registered(pub):
            continue
        missing = (
            not str(d.get("APPLICATION_DATE", "") or "").strip()
            or not _is_nonempty_text(d.get("_ASSIGNEE_CANDIDATES"))
            or not _is_nonempty_text(d.get("_INVENTOR_CANDIDATES"))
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
            or not _is_nonempty_text(doc.get("_ASSIGNEE_CANDIDATES"))
            or not _is_nonempty_text(doc.get("_INVENTOR_CANDIDATES"))
            or not str(doc.get("CPC_CURRENT", "") or "").strip()
        )

    target_apps_by_pub: dict[str, str] = {}
    for d in merged_docs:
        pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
        if not _is_kr_registered(pub):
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
    family_country_set = set(_normalize_family_countries(family_countries or DEFAULT_FAMILY_COUNTRIES))
    for row in rows:
        pub = str(row.get("公報番号", "") or "").strip()
        if not _is_kr_registered(pub):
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


def _supplement_dsi_for_merged_docs(merged_docs: list[dict], api_key: str) -> None:
    """最終補完として DSI_STRENGTH_INDEX を再取得して埋める。"""
    target_pubs = list(OrderedDict.fromkeys(
        str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        for d in merged_docs
        if str(d.get("PUBLICATION_NUMBER", "") or "").strip()
        and not _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX"))
    ))
    if not target_pubs:
        return

    pub_map = fetch_phase1_search_fields_by_publication_number(target_pubs, api_key)

    for d in merged_docs:
        if _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")):
            continue
        pub_key = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        if not pub_key:
            continue
        rec = pub_map.get(pub_key) or {}
        dsi = _to_text_keep_zero(rec.get("DSI_STRENGTH_INDEX"))
        if dsi:
            d["DSI_STRENGTH_INDEX"] = dsi


def _normalize_pubnum_key(text: str) -> str:
    s = str(text or "").strip().upper()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


def _supplement_dsi_for_rows(rows: list[dict], api_key: str) -> None:
    """出力行の DSI index が空欄なら、PUBLICATION_NUMBER 検索で最終補完する。"""
    targets: list[tuple[int, str]] = []
    pubs_for_query: list[str] = []

    for i, row in enumerate(rows):
        if _to_text_keep_zero(row.get("DSI index")):
            continue
        pub = str(row.get("公報番号", "") or "").strip()
        if not pub:
            continue
        targets.append((i, pub))
        pubs_for_query.append(pub)

    pubs_for_query = list(OrderedDict.fromkeys(pubs_for_query))
    if not pubs_for_query:
        return

    docs, _ = _search_docs_with_basic_in_fallback_tolerant(
        "PUBLICATION_NUMBER",
        pubs_for_query,
        ["PUBLICATION_NUMBER", "DSI_STRENGTH_INDEX"],
        api_key,
        timeout=(10, 120),
    )

    dsi_map: dict[str, str] = {}
    for d in docs:
        pub = _normalize_pubnum_key(str(d.get("PUBLICATION_NUMBER", "") or ""))
        dsi = _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX"))
        if pub and dsi and pub not in dsi_map:
            dsi_map[pub] = dsi

    for idx, pub in targets:
        if _to_text_keep_zero(rows[idx].get("DSI index")):
            continue
        dsi = dsi_map.get(_normalize_pubnum_key(pub), "")
        if dsi:
            rows[idx]["DSI index"] = dsi


def _split_pipe_values(text: str) -> list[str]:
    return [x.strip() for x in str(text or "").split("|") if x.strip()]


def _convert_twocell_to_onecell(xlsx_buf: io.BytesIO) -> io.BytesIO:
    """xlsxwriter が生成する twoCellAnchor を oneCellAnchor に変換する。

    twoCellAnchor は画像サイズを 2 つのセル座標間の距離で定義するため、
    Excel がセルを描画する際のピクセル幅が xlsxwriter の想定と異なると
    画像の縦横比が崩れる。oneCellAnchor は <xdr:ext cx cy/> で絶対サイズ
    を指定するため、セルサイズに依存しない。
    """
    XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
    A   = "http://schemas.openxmlformats.org/drawingml/2006/main"

    src = zipfile.ZipFile(xlsx_buf, "r")
    drawing_names = [n for n in src.namelist() if n.startswith("xl/drawings/drawing") and n.endswith(".xml")]
    if not drawing_names:
        return xlsx_buf          # 描画なし – そのまま返す

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename in drawing_names:
                data = _patch_drawing_xml(data, XDR, A)
            dst.writestr(item, data)
    src.close()
    out_buf.seek(0)
    return out_buf


def _patch_drawing_xml(raw: bytes, XDR: str, A: str) -> bytes:
    """drawing XML 内の twoCellAnchor → oneCellAnchor 変換を行う。"""
    ns = {"xdr": XDR, "a": A}
    ET.register_namespace("xdr", XDR)
    ET.register_namespace("a", A)
    ET.register_namespace("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")

    root = ET.fromstring(raw)
    changed = False

    for tca in root.findall("xdr:twoCellAnchor", ns):
        # <a:ext cx="..." cy="..."> から絶対サイズを取得
        a_ext = tca.find(".//a:ext", ns)
        if a_ext is None:
            continue
        cx = a_ext.attrib.get("cx")
        cy = a_ext.attrib.get("cy")
        if not cx or not cy:
            continue

        # <xdr:from> を保持
        xdr_from = tca.find("xdr:from", ns)
        if xdr_from is None:
            continue

        # <xdr:to> を削除
        xdr_to = tca.find("xdr:to", ns)
        if xdr_to is not None:
            tca.remove(xdr_to)

        # <xdr:ext cx="..." cy="..."/> を <xdr:from> の直後に挿入
        xdr_ext = ET.SubElement(tca, f"{{{XDR}}}ext")
        xdr_ext.set("cx", cx)
        xdr_ext.set("cy", cy)
        # xdr:ext は from の直後に来る必要がある
        children = list(tca)
        tca.remove(xdr_ext)
        from_idx = children.index(xdr_from)
        tca.insert(from_idx + 1, xdr_ext)

        # タグ名を変更: twoCellAnchor → oneCellAnchor
        tca.tag = f"{{{XDR}}}oneCellAnchor"
        # editAs 属性を削除（oneCellAnchor には不要）
        if "editAs" in tca.attrib:
            del tca.attrib["editAs"]

        changed = True

    if not changed:
        return raw

    return ET.tostring(root, xml_declaration=True, encoding="UTF-8")


def _fetch_guid_map_by_publication_numbers(pub_numbers: list[str], api_key: str) -> dict[str, str]:
    pubs = list(OrderedDict.fromkeys(
        str(p).strip().upper()
        for p in pub_numbers
        if str(p).strip()
    ))
    if not pubs:
        return {}

    docs, bad_pubs = _search_docs_with_basic_in_fallback_tolerant(
        "PUBLICATION_NUMBER",
        pubs,
        ["PUBLICATION_NUMBER", "GUID"],
        api_key,
        timeout=(10, 120),
    )
    if bad_pubs:
        st.warning(
            f"Phase 11: 公開番号GUID補完検索で 400 要因の値を {len(bad_pubs)} 件スキップしました。"
        )

    out: dict[str, str] = {}
    for d in docs:
        pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip().upper()
        guid = str(d.get("GUID", "") or "").strip()
        if pub and guid and pub not in out:
            out[pub] = guid
    return out


def _supplement_jp_registered_author_abstracts(rows: list[dict], api_key: str) -> None:
    """JP登録行の抄録を、公開番号のGUID経由で取得した抄録で上書きする。"""
    candidate_pubnums: list[str] = []
    target_rows: list[tuple[int, list[str]]] = []

    for idx, row in enumerate(rows):
        country = str(row.get("国コード", "") or "").strip().upper()
        if country != "JP":
            continue

        current_pub = str(row.get("公報番号", "") or "").strip().upper()
        registered_pub = str(row.get("登録番号", "") or "").strip().upper()
        publication_numbers = [p.upper() for p in _split_pipe_values(row.get("公開番号", ""))]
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

    guid_map = _fetch_guid_map_by_publication_numbers(candidate_pubnums, api_key)
    target_guids = list(OrderedDict.fromkeys(
        guid_map.get(pub, "")
        for pub in candidate_pubnums
        if guid_map.get(pub, "")
    ))
    if not target_guids:
        return

    author_abstract_map = fetch_author_abstracts_by_guid(target_guids, api_key)

    for idx, publication_numbers in target_rows:
        for pub in publication_numbers:
            guid = guid_map.get(pub, "")
            abstract_text = str(author_abstract_map.get(guid, "") or "").strip()
            if abstract_text:
                rows[idx]["抄録"] = abstract_text
                break


# ================================================================
# ⑤ 処理実行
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
    """test-get-some-values.py の main() 相当処理"""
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
    need_doc_phase = bool(PHASE1_DOC_DEPENDENT_FIELDS & api_target_fields)
    need_title = "タイトル" in api_target_fields
    need_priorities = "優先権情報" in api_target_fields
    need_assignee_codes = "出願人コード" in api_target_fields

    if not needs_any_api:
        rows = _append_missing_input_pub_rows([], pub_numbers)
        rows = _reorder_rows_by_input_pubnums(rows, pub_numbers)
        return rows

    normalized_family_countries = _normalize_family_countries(family_countries or DEFAULT_FAMILY_COUNTRIES)
    progress = st.progress(0, text="Phase 1: 公報番号で検索中...")

    # Phase 1
    docs, bad_light = _fetch_publication_docs_tolerant(pub_numbers, PHASE1_SEARCH_FIELDS, api_key)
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
            one_docs, one_bad = _fetch_publication_docs_tolerant([pn], PHASE1_SEARCH_FIELDS, api_key)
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
        search_guid_fields = _build_phase1_search_by_guid_fields(api_target_fields)
        if len(search_guid_fields) > 1:
            search_fields_map = {}
            search_docs = _search_guid_docs_with_string_fallback(phase1_guids, search_guid_fields, api_key)
            for d in search_docs:
                g = str(d.get("GUID", "") or "").strip()
                if not g:
                    continue
                search_fields_map[g] = {
                    "PUBLICATION_DATE": str(d.get("PUBLICATION_DATE", "") or "").strip(),
                    "APPLICATION_DATE": str(d.get("APPLICATION_DATE", "") or "").strip(),
                    "DSI_STRENGTH_INDEX": _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
                }

        doc_fields_map: dict[str, dict] = {}
        phase1_doc_fields = _build_phase1_doc_fields(api_target_fields)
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
            app_search_fields = _build_phase1_search_by_app_fields(api_target_fields)
            if len(app_search_fields) > 2:
                docs_by_app, bad_app = _search_docs_with_basic_in_fallback_tolerant(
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
                        "DSI_STRENGTH_INDEX": _to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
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
    merged_docs = aggregate_docs(docs)
    progress.progress(20, text=f"Phase 2 完了: {len(merged_docs)} 件に集約")

    # Phase 3 HEAVY
    if need_heavy:
        pubs_raw = list(OrderedDict.fromkeys(
            str(d.get("PUBLICATION_NUMBER", "")).strip()
            for d in merged_docs
            if str(d.get("PUBLICATION_NUMBER", "")).strip()
        ))
        pubs, heavy_invalid_samples = _extract_publication_numbers(pd.Series(pubs_raw))
        if heavy_invalid_samples:
            st.warning(
                f"Phase 3: API結果由来の公報番号で形式不正を {len(heavy_invalid_samples)} 件除外しました。"
            )
        if pubs:
            progress.progress(25, text="Phase 3: 詳細フィールド取得中...")
            try:
                heavy_docs, bad_heavy = _fetch_publication_docs_tolerant(pubs, FIELDS_REQ_HEAVY, api_key)
                if bad_heavy:
                    st.warning(
                        f"Phase 3: API 400要因の公報番号を {len(bad_heavy)} 件スキップしました。"
                    )
            except requests.HTTPError as e:
                status = getattr(e.response, "status_code", None)
                if status == 400:
                    # 念のため入力由来の公報番号で再実行（不正値混入時のフォールバック）
                    st.warning("Phase 3: 400発生のため、入力ファイルの公報番号で再試行します。")
                    heavy_docs, bad_heavy_fallback = _fetch_publication_docs_tolerant(pub_numbers, FIELDS_REQ_HEAVY, api_key)
                    if bad_heavy_fallback:
                        st.warning(
                            f"Phase 3(再試行): API 400要因の公報番号を {len(bad_heavy_fallback)} 件スキップしました。"
                        )
                else:
                    raise
            merge_heavy_fields(merged_docs, heavy_docs)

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
        claims_map = fetch_claims_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            rec = claims_map.get(g)
            if rec:
                d["_CLAIMS"]              = normalize_claim_text(rec.get("CLAIMS", ""))
                d["_INDEPENDENT_CLAIMS"]  = normalize_claim_text(rec.get("INDEPENDENT_CLAIMS", ""))
                d["_FIRST_CLAIM"]         = normalize_claim_text(rec.get("FIRST_CLAIM", ""))
    else:
        progress.progress(65, text="Phase 4 スキップ")

    # Phase 5 Abstracts
    if include_author_abstract and guids:
        progress.progress(66, text="Phase 5: 抄録取得中...")
        author_abstract_map = fetch_author_abstracts_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            d["_AUTHOR_ABSTRACT"] = author_abstract_map.get(g, "")

    if include_dwpi_abstract and guids:
        progress.progress(70, text="Phase 5: DWPI 抄録取得中...")
        abstract_map = fetch_abstracts_by_guid(guids, api_key)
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
        priorities_map = fetch_priorities_by_guid(guids, api_key)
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
        app_map = build_appnum_to_pub_map(app_numbers, api_key)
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
        fam_map = build_acc_to_dwpi_family_map(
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
    rows = build_output_rows(merged_docs, app_map, fam_map)
    _supplement_kr_registered_in_rows(rows, family_countries=normalized_family_countries)
    rows = _dedupe_rows_by_pubnum(rows)
    rows = _append_missing_input_pub_rows(rows, pub_numbers)
    rows = _reorder_rows_by_input_pubnums(rows, pub_numbers)
    progress.progress(100, text=f"完了: {len(rows)} 行を生成しました")
    progress.empty()
    return rows


if run_btn and pub_numbers and api_key_input:
    try:
        input_df = st.session_state.get("source_df")
        input_pub_col = st.session_state.get("target_col")
        input_record_map: dict[str, dict] = {}
        resolved_input_cols: dict[str, str] = {}
        if isinstance(input_df, pd.DataFrame) and input_pub_col in input_df.columns:
            input_record_map = _build_input_record_map(input_df, input_pub_col)
            resolved_input_cols = _resolve_input_columns(input_df, selected_fields)

        api_target_fields, input_covered_fields = _compute_api_target_fields(
            selected_fields=selected_fields,
            resolved_input_cols=resolved_input_cols,
            use_input_priority=use_input_priority,
        )

        if use_input_priority and input_covered_fields:
            covered_preview = sorted(input_covered_fields)
            st.info(
                "入力列で充足されるため API 取得を抑止した項目: "
                f"{len(input_covered_fields)} 件"
            )
            with st.expander("API取得抑止項目の一覧"):
                st.write(covered_preview)

        with st.spinner("処理中..."):
            include_dwpi_abstract = any(
                f in api_target_fields
                for f in ["DWPI抄録（新規性）", "DWPI抄録（優位性）", "DWPI抄録（用途）"]
            )
            include_author_abstract = "抄録" in api_target_fields
            include_claims = any(
                f in api_target_fields
                for f in ["請求項1", "独立請求項", "全請求項"]
            )
            rows = run_pipeline(
                pub_numbers,
                api_key_input,
                include_dwpi_abstract,
                include_author_abstract,
                include_claims=include_claims,
                family_countries=selected_family_countries,
                api_target_fields=api_target_fields,
            )

        if input_record_map:
            rows = _apply_input_overrides(
                rows=rows,
                input_record_map=input_record_map,
                resolved_input_cols=resolved_input_cols,
                target_fields=selected_fields,
                use_input_priority=use_input_priority,
            )

        # 最終安全網: 出力行で DSI index が空のものを再補完
        if "DSI index" in api_target_fields:
            _supplement_dsi_for_rows(rows, api_key_input)
        if include_author_abstract:
            _supplement_jp_registered_author_abstracts(rows, api_key_input)

        st.session_state["result_rows"] = rows
        st.session_state["selected_fields"] = selected_fields
        st.session_state["family_output_labels"] = family_output_labels
        st.success(f"✅ 処理完了: {len(rows)} 行")

    except Exception as e:
        logger.exception("パイプライン実行中にエラーが発生しました")
        st.error(f"エラーが発生しました: {e}")


def _build_xlsx_bytes(
    df_out: pd.DataFrame,
    input_pub_link_map: dict,
    col_widths: dict,
) -> bytes:
    """Cover シートと List シートを持つ Excel ブックを組み立てて bytes を返す。"""
    xlsx_buf = io.BytesIO()
    workbook = xlsxwriter.Workbook(xlsx_buf, {'in_memory': True})

    # Cover sheet
    cover_ws = workbook.add_worksheet("Cover")
    fmt_cover_base = workbook.add_format({
        'font_name': 'Meiryo UI',
        'font_size': 10,
        'font_color': '#000000',
        'bg_color': '#FFFFFF',
        'pattern': 1,
    })
    fmt_cover_title = workbook.add_format({
        'font_name': 'Meiryo UI',
        'font_size': 24,
        'bold': True,
        'underline': 1,
        'font_color': '#000000',
        'bg_color': '#FFFFFF',
        'pattern': 1,
    })
    fmt_list_title = workbook.add_format({
        'font_name': 'Meiryo UI',
        'font_size': 14,
        'bold': True,
        'font_color': '#000000',
        'bg_color': '#FFFFFF',
        'pattern': 1,
    })

    # Apply white background and base font to entire sheet via full column range.
    cover_ws.set_column(0, 16383, 8.43, fmt_cover_base)
    cover_ws.write('B3', '株式会社○○ 御中', fmt_cover_title)
    cover_ws.write('B14', '特許データファイル', fmt_list_title)
    cover_ws.write('B17', time.strftime('%Y/%m/%d'), fmt_cover_base)
    cover_ws.write('B18', 'クラリベイト・アナリティクス・ジャパン株式会社', fmt_cover_base)
    logo_path = os.path.join(_here, "Clarivate-Logo-RGB_Horizontal-composition_Color7.png")
    if os.path.isfile(logo_path):
        cover_ws.insert_image('B20', logo_path, {
            # セルサイズの影響を受けず、画像ファイルを無加工の等倍で配置する。
            'object_position': 3,
            'x_scale': 1.0,
            'y_scale': 1.0,
        })

    worksheet = workbook.add_worksheet("List")

    fmt_header = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10, 'bold': True,
        'border': 1, 'valign': 'vcenter',
        'bg_color': '#DFE1E2',
    })
    fmt_body = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10,
        'border': 1, 'valign': 'top', 'text_wrap': True,
    })
    fmt_pub_link = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10,
        'border': 1, 'valign': 'top', 'text_wrap': True,
        'font_color': '#0563C1', 'underline': True,
    })
    fmt_pdf_fallback = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10,
        'border': 1, 'valign': 'vcenter', 'align': 'center',
        'font_color': '#0563C1', 'underline': True,
    })

    cols = list(df_out.columns)
    pdf_col_idx = cols.index("PDFリンク") if "PDFリンク" in cols else None
    pub_col_idx = cols.index("公報番号") if "公報番号" in cols else None
    for ci, cname in enumerate(cols):
        worksheet.set_column(ci, ci, col_widths.get(str(cname), 10))

    # 先頭行を固定（Freeze panes）
    worksheet.freeze_panes(1, 0)

    # ヘッダー行
    worksheet.set_row(0, 18)
    for ci, cname in enumerate(cols):
        worksheet.write(0, ci, cname, fmt_header)

    # PDF アイコンファイル確認
    pdf_icon_path = os.path.join(_here, "pdf_icon.png")
    can_embed_pdf_icon = os.path.isfile(pdf_icon_path)

    # データ行
    for ri, row_dict in enumerate(df_out.to_dict('records'), start=1):
        worksheet.set_row(ri, 80)
        for ci, cname in enumerate(cols):
            raw = row_dict.get(cname)
            try:
                is_na = pd.isna(raw)
            except (TypeError, ValueError):
                is_na = False
            val = "" if is_na else str(raw)

            if pub_col_idx is not None and ci == pub_col_idx:
                pub_key = val.strip().upper()
                pub_url = str(input_pub_link_map.get(pub_key, "")).strip()
                if pub_url.lower().startswith(("http://", "https://")):
                    worksheet.write_url(ri, ci, pub_url, fmt_pub_link, val)
                else:
                    worksheet.write(ri, ci, val, fmt_body)
                continue

            if pdf_col_idx is not None and ci == pdf_col_idx:
                url = val.strip()
                if url.lower().startswith(("http://", "https://")):
                    # 空セルを書いて罫線を保持
                    worksheet.write(ri, ci, "", fmt_body)
                    if can_embed_pdf_icon:
                        # 画像自体にハイパーリンクを埋め込む
                        worksheet.insert_image(ri, ci, pdf_icon_path, {
                            'url': url,
                            'object_position': 1,
                            'x_scale': 1,
                            'y_scale': 1,
                            'x_offset': 4,
                            'y_offset': 4,
                        })
                    else:
                        # アイコン未配置時は「📄」テキストリンク
                        worksheet.write_url(ri, ci, url, fmt_pdf_fallback, "📄")
                else:
                    worksheet.write(ri, ci, val, fmt_body)
            else:
                worksheet.write(ri, ci, val, fmt_body)

    workbook.close()
    xlsx_buf.seek(0)
    xlsx_buf = _convert_twocell_to_onecell(xlsx_buf)
    return xlsx_buf.getvalue()


def _get_export_bytes(
    df_out: pd.DataFrame,
    input_pub_link_map: dict,
    col_widths: dict,
) -> tuple[bytes, bytes]:
    """Excel/CSV のバイト列を session_state にメモ化して返す。

    再実行のたびに画像埋め込みと zip 再圧縮が走るのを避ける。
    """
    csv_text = df_out.to_csv(index=False)
    digest = hashlib.sha256()
    digest.update(csv_text.encode("utf-8"))
    digest.update(repr(sorted(input_pub_link_map.items())).encode("utf-8"))
    digest.update(repr(list(df_out.columns)).encode("utf-8"))
    key = digest.hexdigest()

    cached = st.session_state.get("_export_cache")
    if isinstance(cached, tuple) and len(cached) == 3 and cached[0] == key:
        return cached[1], cached[2]

    xlsx_bytes = _build_xlsx_bytes(df_out, input_pub_link_map, col_widths)
    csv_bytes = csv_text.encode("utf-8-sig")
    st.session_state["_export_cache"] = (key, xlsx_bytes, csv_bytes)
    return xlsx_bytes, csv_bytes


# ================================================================
# ⑥ 結果表示・ダウンロード
# ================================================================
if "result_rows" in st.session_state:
    rows = st.session_state["result_rows"]
    selected_fields = st.session_state.get("selected_fields", OUTPUT_FIELDS)
    family_output_labels_result = st.session_state.get(
        "family_output_labels",
        _build_family_output_labels(DEFAULT_FAMILY_COUNTRIES),
    )
    if not isinstance(family_output_labels_result, dict):
        family_output_labels_result = _build_family_output_labels(DEFAULT_FAMILY_COUNTRIES)
    selected_fields_display = [
        family_output_labels_result.get(col, col)
        for col in selected_fields
    ]
    input_pub_link_map = st.session_state.get("input_pub_link_map", {})
    if not isinstance(input_pub_link_map, dict):
        input_pub_link_map = {}

    st.header("4. 結果")

    dated_base_name = f"{time.strftime('%Y%m%d')}_特許データファイル"

    df_out = pd.DataFrame(rows)
    for col in selected_fields:
        if col not in df_out.columns:
            df_out[col] = ""
    df_out = df_out[selected_fields]
    df_out = df_out.rename(columns={
        src: dst
        for src, dst in family_output_labels_result.items()
        if src in df_out.columns and src != dst
    })
    df_out = df_out[selected_fields_display]

    # 列幅定義（画面表示・Excel出力で共用）
    _col_widths = {
        "国コード": 8, "国名コード": 8, "ステータス": 8,
        "ファミリ番号": 12,
        "公報番号": 16, "公開番号": 16, "登録番号": 16, "出願番号": 16,
        "分類コード": 14, "ランク": 14, "その他": 14, "OTHER": 14, "MEMO1": 14, "MEMO2": 14,
        "公開日": 11, "出願日": 11, "登録日": 11,
        "出願人/権利者": 30, "特許分類": 30, "優先権情報": 30,
        "五庁有効ファミリ": 30, "五庁失効ファミリ": 30, "その他ファミリ": 30,
        "DWPIファミリ": 30, "発明者": 20,
        "PDFリンク": 5,
        "タイトル": 36, "DWPIタイトル": 36, "抄録": 36,
        "DWPI抄録（新規性）": 36, "DWPI抄録（優位性）": 36, "DWPI抄録（用途）": 36,
        "請求項1": 36, "独立請求項": 36, "全請求項": 36,
    }
    for base in ("五庁有効ファミリ", "五庁失効ファミリ", "その他ファミリ"):
        dynamic_name = family_output_labels_result.get(base, base)
        _col_widths[dynamic_name] = 30

    preview_cols = list(selected_fields_display)

    # column_config で全列を統一幅に設定
    col_config_dict = {}
    for col_name in preview_cols:
        col_config_dict[col_name] = column_config.Column(width="small")

    st.dataframe(df_out[preview_cols], column_config=col_config_dict, width='stretch', height=420)

    xlsx_bytes, csv_bytes = _get_export_bytes(df_out, input_pub_link_map, _col_widths)

    st.download_button(
        label="⬇️ Excel ダウンロード",
        data=xlsx_bytes,
        file_name=f"{dated_base_name}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    st.download_button(
        label="⬇️ CSV ダウンロード",
        data=csv_bytes,
        file_name=f"{dated_base_name}.csv",
        mime="text/csv",
    )