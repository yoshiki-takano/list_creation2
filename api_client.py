# -*- coding: utf-8 -*-
"""Clarivate Patents API への HTTP アクセス層。

リトライ・ページング・BASIC IN のフォールバックをここに集約する。
"""

import time
from collections import OrderedDict
from typing import Callable

import requests
import streamlit as st

import patent_core
from constants import PHASE1_DOC_FIELDS, PHASE1_SEARCH_BY_PUB_FIELDS
from text_utils import (
    extract_dwpi_assignee_codes,
    format_title_by_priority,
    to_text_keep_zero,
)

API_URL = patent_core.API_URL
DOC_API_URL = patent_core.DOC_API_URL
DOC_BATCH_SIZE = int(patent_core.DOC_BATCH_SIZE)
BATCH_SIZE = int(patent_core.BATCH_SIZE)
DEFAULT_TIMEOUT = patent_core.TIMEOUT

SEARCH_PAGE_LIMIT = 1000
RETRY_ATTEMPTS = 3
RETRIABLE_STATUS = (408, 429, 500, 502, 503, 504)
# 一部の値だけが原因で失敗した場合に、チャンク分割で切り分ける対象ステータス。
SPLITTABLE_STATUS = (400, 408, 429, 500, 502, 503, 504)


def _headers(api_key: str) -> dict[str, str]:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _post_with_retry(
    session: requests.Session,
    url: str,
    payload: dict,
    api_key: str,
    timeout=None,
    attempts: int = RETRY_ATTEMPTS,
) -> dict:
    """指数バックオフ付きで POST し、JSON を返す。

    429 は Retry-After を尊重する。再試行不能なステータスは即座に送出する。
    """
    delay = 1.0
    headers = _headers(api_key)
    for a in range(1, attempts + 1):
        try:
            r = session.post(url, headers=headers, json=payload, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if (status not in RETRIABLE_STATUS) or (a == attempts):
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


def _dedupe(values, upper: bool = False) -> list[str]:
    cleaned = (str(v).strip().upper() if upper else str(v).strip() for v in values)
    return list(OrderedDict.fromkeys(v for v in cleaned if v))


# ================================================================
# patents/document/json
# ================================================================
def fetch_doc_fields_by_guid(
    guids: list[str],
    fields: list[str],
    api_key: str,
    extract: Callable[[dict], object],
) -> dict:
    """Document API を GUID バッチで叩き、GUID -> extract(record) を返す。"""
    guids = _dedupe(guids)
    req_fields = list(OrderedDict.fromkeys(fields))
    if not guids or not req_fields:
        return {}

    out: dict = {}
    with requests.Session() as s:
        for i in range(0, len(guids), DOC_BATCH_SIZE):
            payload = {
                "GUIDS": guids[i:i + DOC_BATCH_SIZE],
                "FIELDS": req_fields,
            }
            j = _post_with_retry(s, DOC_API_URL, payload, api_key, timeout=DEFAULT_TIMEOUT)
            res = j.get("results", {}) or {}
            if not isinstance(res, dict):
                continue
            for guid_key, rec in res.items():
                out[str(guid_key)] = extract(rec if isinstance(rec, dict) else {})
    return out


def _extract_title(rec: dict) -> str:
    titles_raw = rec.get("TITLES")
    titles_text_raw = rec.get("TITLES.TEXT")
    if titles_raw is None and titles_text_raw is not None:
        titles_raw = titles_text_raw
    return format_title_by_priority(titles_raw, titles_text_raw)


def fetch_titles_by_guid(guids: list[str], api_key: str) -> dict[str, str]:
    """Streamlit 側のタイトル取得（採用順をUI要件に合わせる）。"""
    return fetch_doc_fields_by_guid(
        guids,
        ["GUID", "TITLES", "TITLES.TEXT"],
        api_key,
        _extract_title,
    )


def fetch_assignee_codes_by_guid(guids: list[str], api_key: str) -> dict[str, list[str]]:
    """Document API から GUID ごとに DWPI_ASSIGNEES.CODE を取得する。"""
    return fetch_doc_fields_by_guid(
        guids,
        ["GUID", "DWPI_ASSIGNEES"],
        api_key,
        lambda rec: extract_dwpi_assignee_codes(rec.get("DWPI_ASSIGNEES")),
    )


PHASE1_DOC_RECORD_KEYS = (
    "DWPI_ACCESSION_NUMBER",
    "PUBLICATION_NUMBER",
    "DEAD_ALIVE_STATUS",
    "APPLICATION_NUMBER",
    "GRANT_DATE",
    "DWPI_TITLE",
)


def fetch_phase1_doc_fields_by_guid(
    guids: list[str],
    api_key: str,
    fields: list[str] | None = None,
) -> dict[str, dict]:
    """Document API から GUID ごとに Phase 1 補完項目を取得する。"""
    return fetch_doc_fields_by_guid(
        guids,
        fields or PHASE1_DOC_FIELDS,
        api_key,
        lambda rec: {k: str(rec.get(k, "") or "").strip() for k in PHASE1_DOC_RECORD_KEYS},
    )


# ================================================================
# patents/search
# ================================================================
def search_docs_with_basic_in_fallback(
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

    if timeout is None:
        timeout = DEFAULT_TIMEOUT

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
                "LIMIT": SEARCH_PAGE_LIMIT,
                "OFFSET": offset,
            }
            j = _post_with_retry(session, API_URL, payload, api_key, timeout=timeout)
            docs = j.get("result", [])
            if not isinstance(docs, list):
                break
            got.extend(docs)
            if len(docs) < SEARCH_PAGE_LIMIT:
                break
            offset += SEARCH_PAGE_LIMIT
        return got

    out: list[dict] = []
    with requests.Session() as s:
        for i in range(0, len(values), BATCH_SIZE):
            chunk = values[i:i + BATCH_SIZE]
            docs = _fetch_chunk(s, chunk, value_as_string=False)
            if not docs:
                docs = _fetch_chunk(s, chunk, value_as_string=True)
            out.extend(docs)

    return out


def search_guid_docs_with_string_fallback(guids: list[str], fields: list[str], api_key: str) -> list[dict]:
    """GUID検索で BASIC IN(array) が0件のとき BASIC IN(string) へフォールバックする。"""
    return search_docs_with_basic_in_fallback("GUID", guids, fields, api_key)


def search_docs_with_basic_in_fallback_tolerant(
    field_name: str,
    values: list[str],
    fields: list[str],
    api_key: str,
    split_size: int = BATCH_SIZE,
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
            docs.extend(search_docs_with_basic_in_fallback(field_name, chunk, fields, api_key, timeout=timeout))
            return
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            # 4xx/5xx のうち再試行後も失敗したチャンクは分割して隔離する。
            # 特に 504 は一時的負荷やサイズ依存の失敗があるため、分割で救えるケースがある。
            if status not in SPLITTABLE_STATUS:
                raise
        except requests.RequestException:
            # HTTPステータスが取れない通信系失敗も、分割で継続を試みる。
            pass

        if len(chunk) == 1:
            bad_values.append(chunk[0])
            return
        mid = len(chunk) // 2
        _fetch_chunk(chunk[:mid])
        _fetch_chunk(chunk[mid:])

    step = max(1, int(split_size))
    for i in range(0, len(cleaned), step):
        _fetch_chunk(cleaned[i:i + step])

    return docs, list(OrderedDict.fromkeys(bad_values))


def fetch_publication_docs_tolerant(
    values: list[str],
    fields: list[str],
    api_key: str,
) -> tuple[list[dict], list[str]]:
    """PUBLICATION_NUMBER検索で400/504等が混ざっても、問題値を隔離して処理継続する。"""
    docs: list[dict] = []
    bad_values: list[str] = []

    def _fetch_chunk(chunk: list[str]) -> None:
        if not chunk:
            return
        try:
            docs.extend(patent_core.fetch_by_in("PUBLICATION_NUMBER", chunk, fields, api_key))
            return
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if status not in SPLITTABLE_STATUS:
                raise
        except requests.RequestException:
            pass

        if len(chunk) == 1:
            bad_values.append(chunk[0])
            return
        mid = len(chunk) // 2
        _fetch_chunk(chunk[:mid])
        _fetch_chunk(chunk[mid:])

    # 大きすぎる再帰を避けるため、先に80件単位で分割してから隔離処理
    for i in range(0, len(values), BATCH_SIZE):
        _fetch_chunk(values[i:i + BATCH_SIZE])

    return docs, list(OrderedDict.fromkeys(bad_values))


def fetch_phase1_search_fields_by_publication_number(pub_numbers: list[str], api_key: str) -> dict[str, dict]:
    """patents/search を PUBLICATION_NUMBER で照会し、日付/DSI を取得する。"""
    pub_numbers = _dedupe(pub_numbers, upper=True)
    if not pub_numbers:
        return {}

    docs, bad_pub = search_docs_with_basic_in_fallback_tolerant(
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
            "DSI_STRENGTH_INDEX": to_text_keep_zero(d.get("DSI_STRENGTH_INDEX")),
        }
    return out


def fetch_guid_map_by_publication_numbers(pub_numbers: list[str], api_key: str) -> dict[str, str]:
    """公報番号 -> GUID のマップを構築する。"""
    pubs = _dedupe(pub_numbers, upper=True)
    if not pubs:
        return {}

    docs, bad_pubs = search_docs_with_basic_in_fallback_tolerant(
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
