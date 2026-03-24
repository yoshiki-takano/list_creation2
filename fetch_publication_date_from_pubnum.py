# -*- coding: utf-8 -*-
"""
Fetch PUBLICATION_DATE from PUBLICATION_NUMBER.

Usage examples:
  python fetch_publication_date_from_pubnum.py --pub KR2806383B1 --pub KR2816081B1
  python fetch_publication_date_from_pubnum.py --pub KR2806383B1,KR2816081B1

Auth:
  Set environment variable IP_DATA_API
"""

import argparse
import json
import os
import re
import sys
import time
from collections import OrderedDict
from typing import Any

import requests

API_URL = "https://api.clarivate.com/patents/search"
DOC_API_URL = "https://api.clarivate.com/patents/document/json/"
API_KEY_ENV = "IP_DATA_API"
TIMEOUT = (10, 60)
BATCH_SIZE = 80
DOC_BATCH_SIZE = 40


def _headers(api_key: str) -> dict[str, str]:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _uniq(values: list[str]) -> list[str]:
    return list(OrderedDict.fromkeys([v for v in values if v]))


def _append_unique(map_obj: dict[str, list[str]], key: str, value: str) -> None:
    v = str(value or "").strip()
    if not v:
        return
    bucket = map_obj.setdefault(key, [])
    if v not in bucket:
        bucket.append(v)


def _pick_date(exact_values: list[str], other_values: list[str]) -> str:
    """複数候補時は同一PUBLICATION_NUMBER由来を優先し、なければ先頭候補を返す。"""
    if exact_values:
        return exact_values[0]
    if other_values:
        return other_values[0]
    return ""


def _pick_app_date(
    exact_values: list[str],
    other_values: list[str],
    dwpi_entries: list[tuple[str, str]],
    input_pub: str,
) -> str:
    """application_date 選択:
    stages 2/3 の一致優先 → stages 2/3 の非一致先頭 →
    DWPI 結果から国優先（同一国 > US > JP > 先頭）
    """
    if exact_values:
        return exact_values[0]
    if other_values:
        return other_values[0]
    if not dwpi_entries:
        return ""
    input_country = input_pub[:2].upper()
    for priority in [input_country, "US", "JP"]:
        for date, src_pub in dwpi_entries:
            if src_pub[:2].upper() == priority:
                return date
    return dwpi_entries[0][0]


def _normalize_pubnum(text: str) -> str:
    s = str(text or "").strip().upper()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


def _normalize_dwpi_accession(text: str) -> str:
    s = str(text or "").strip().upper()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


def _split_pub_inputs(raw_items: list[str]) -> list[str]:
    out: list[str] = []
    for raw in raw_items:
        for part in re.split(r"[,\n\r\t;|]+", str(raw)):
            p = _normalize_pubnum(part)
            if p:
                out.append(p)
    return _uniq(out)


def _post_with_retry(
    session: requests.Session,
    headers: dict[str, str],
    payload: dict[str, Any],
    url: str = API_URL,
    attempts: int = 3,
) -> dict[str, Any]:
    delay = 1.0
    for i in range(1, attempts + 1):
        try:
            r = session.post(url, headers=headers, json=payload, timeout=TIMEOUT)
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            retriable = status in (408, 429, 500, 502, 503, 504)
            if (not retriable) or (i == attempts):
                raise
            if status == 429:
                ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                time.sleep(wait)
            else:
                time.sleep(delay)
            delay *= 2
        except requests.RequestException:
            if i == attempts:
                raise
            time.sleep(delay)
            delay *= 2
    return {}


def _search_pub_dates_batch(
    session: requests.Session,
    api_key: str,
    pubs: list[str],
) -> list[dict[str, Any]]:
    payload = {
        "QUERY": {
            "ALG": "BASIC",
            "FIELD": "PUBLICATION_NUMBER",
            "OP": "IN",
            "VALUE": ",".join(pubs),
        },
        "FIELDS": ["PUBLICATION_NUMBER", "PUBLICATION_DATE", "APPLICATION_DATE"],
        "LIMIT": 1000,
        "OFFSET": 0,
    }
    j = _post_with_retry(session, _headers(api_key), payload)
    docs = j.get("result", []) if isinstance(j, dict) else []
    return docs if isinstance(docs, list) else []


def _search_pub_guid_batch(
    session: requests.Session,
    api_key: str,
    pubs: list[str],
) -> list[dict[str, Any]]:
    payload = {
        "QUERY": {
            "ALG": "BASIC",
            "FIELD": "PUBLICATION_NUMBER",
            "OP": "IN",
            "VALUE": ",".join(pubs),
        },
        "FIELDS": ["PUBLICATION_NUMBER", "GUID"],
        "LIMIT": 1000,
        "OFFSET": 0,
    }
    j = _post_with_retry(session, _headers(api_key), payload)
    docs = j.get("result", []) if isinstance(j, dict) else []
    return docs if isinstance(docs, list) else []


def _search_pub_dates_by_guid_batch(
    session: requests.Session,
    api_key: str,
    guids: list[str],
) -> list[dict[str, Any]]:
    payload = {
        "QUERY": {
            "ALG": "BASIC",
            "FIELD": "GUID",
            "OP": "IN",
            "VALUE": ",".join(guids),
        },
        "FIELDS": ["GUID", "PUBLICATION_NUMBER", "PUBLICATION_DATE", "APPLICATION_DATE"],
        "LIMIT": 1000,
        "OFFSET": 0,
    }
    j = _post_with_retry(session, _headers(api_key), payload)
    docs = j.get("result", []) if isinstance(j, dict) else []
    return docs if isinstance(docs, list) else []


def _fetch_dwpi_by_guid_document_batch(
    session: requests.Session,
    api_key: str,
    guids: list[str],
) -> list[dict[str, Any]]:
    payload = {
        "GUIDS": guids,
        "FIELDS": ["GUID", "DWPI_ACCESSION_NUMBER"],
    }
    j = _post_with_retry(session, _headers(api_key), payload, url=DOC_API_URL)
    results = j.get("results", {}) if isinstance(j, dict) else {}
    if not isinstance(results, dict):
        return []

    out: list[dict[str, Any]] = []
    for guid_key, rec in results.items():
        if not isinstance(rec, dict):
            continue
        out.append(
            {
                "GUID": str(guid_key or "").strip(),
                "DWPI_ACCESSION_NUMBER": rec.get("DWPI_ACCESSION_NUMBER"),
            }
        )
    return out


def _search_pub_dates_by_dwpi_batch(
    session: requests.Session,
    api_key: str,
    dwpi_accessions: list[str],
) -> list[dict[str, Any]]:
    payload = {
        "QUERY": {
            "ALG": "BASIC",
            "FIELD": "DWPI_ACCESSION_NUMBER",
            "OP": "IN",
            "VALUE": ",".join(dwpi_accessions),
        },
        "FIELDS": ["DWPI_ACCESSION_NUMBER", "PUBLICATION_NUMBER", "PUBLICATION_DATE", "APPLICATION_DATE"],
        "LIMIT": 1000,
        "OFFSET": 0,
    }
    j = _post_with_retry(session, _headers(api_key), payload)
    docs = j.get("result", []) if isinstance(j, dict) else []
    return docs if isinstance(docs, list) else []


def fetch_publication_dates(pub_numbers: list[str], api_key: str) -> list[dict[str, Any]]:
    pub_numbers = _uniq([_normalize_pubnum(x) for x in pub_numbers if _normalize_pubnum(x)])
    if not pub_numbers:
        return []

    pub_dates_exact: dict[str, list[str]] = {}
    pub_dates_other: dict[str, list[str]] = {}
    app_dates_exact: dict[str, list[str]] = {}
    app_dates_other: dict[str, list[str]] = {}
    app_dates_dwpi: dict[str, list[tuple[str, str]]] = {}  # {pub: [(app_date, src_pub_number), ...]}
    guid_map: dict[str, str] = {}
    dwpi_map: dict[str, str] = {}

    with requests.Session() as session:
        # 1) GUID は先に確実に取得しておく
        for i in range(0, len(pub_numbers), BATCH_SIZE):
            chunk = pub_numbers[i:i + BATCH_SIZE]
            docs = _search_pub_guid_batch(session, api_key, chunk)
            for d in docs:
                pub = _normalize_pubnum(str(d.get("PUBLICATION_NUMBER", "") or ""))
                if not pub:
                    continue
                guid_map[pub] = str(d.get("GUID", "") or "").strip()

        # 1.5) GUID を使って DWPI_ACCESSION_NUMBER を Document API で別途取得する
        all_guids = _uniq([
            str(guid_map.get(pub, "")).strip()
            for pub in pub_numbers
            if str(guid_map.get(pub, "")).strip()
        ])
        guid_to_dwpi: dict[str, str] = {}
        for i in range(0, len(all_guids), DOC_BATCH_SIZE):
            gchunk = all_guids[i:i + DOC_BATCH_SIZE]
            docs = _fetch_dwpi_by_guid_document_batch(session, api_key, gchunk)
            for d in docs:
                g = str(d.get("GUID", "") or "").strip()
                if not g:
                    continue
                dwpi = _normalize_dwpi_accession(str(d.get("DWPI_ACCESSION_NUMBER", "") or ""))
                if dwpi:
                    guid_to_dwpi[g] = dwpi

        for pub in pub_numbers:
            g = str(guid_map.get(pub, "")).strip()
            if not g:
                continue
            dwpi = _normalize_dwpi_accession(str(guid_to_dwpi.get(g, "") or ""))
            if dwpi:
                dwpi_map[pub] = dwpi

        # 2) 公報番号起点で公開日を取得（この段は同一PUBLICATION_NUMBER一致）
        for i in range(0, len(pub_numbers), BATCH_SIZE):
            chunk = pub_numbers[i:i + BATCH_SIZE]
            docs = _search_pub_dates_batch(session, api_key, chunk)
            for d in docs:
                pub = _normalize_pubnum(str(d.get("PUBLICATION_NUMBER", "") or ""))
                if not pub:
                    continue
                if pub in pub_numbers:
                    _append_unique(pub_dates_exact, pub, str(d.get("PUBLICATION_DATE", "") or "").strip())
                    _append_unique(app_dates_exact, pub, str(d.get("APPLICATION_DATE", "") or "").strip())

        # 3) まだ一致候補が空のものは GUID 起点で patents/search を再照会
        missing_pubs = [
            pub for pub in pub_numbers
            if not pub_dates_exact.get(pub, []) and str(guid_map.get(pub, "")).strip()
        ]
        missing_guids = _uniq([str(guid_map.get(pub, "")).strip() for pub in missing_pubs if str(guid_map.get(pub, "")).strip()])
        if missing_guids:
            guid_docs_by_guid: dict[str, list[dict[str, Any]]] = {}
            for i in range(0, len(missing_guids), BATCH_SIZE):
                gchunk = missing_guids[i:i + BATCH_SIZE]
                docs = _search_pub_dates_by_guid_batch(session, api_key, gchunk)
                for d in docs:
                    g = str(d.get("GUID", "") or "").strip()
                    if not g:
                        continue
                    guid_docs_by_guid.setdefault(g, []).append(d)

            for pub in missing_pubs:
                g = str(guid_map.get(pub, "")).strip()
                if not g:
                    continue
                for d in guid_docs_by_guid.get(g, []):
                    rec_pub = _normalize_pubnum(str(d.get("PUBLICATION_NUMBER", "") or ""))
                    if rec_pub == pub:
                        _append_unique(pub_dates_exact, pub, str(d.get("PUBLICATION_DATE", "") or "").strip())
                        _append_unique(app_dates_exact, pub, str(d.get("APPLICATION_DATE", "") or "").strip())
                    else:
                        _append_unique(pub_dates_other, pub, str(d.get("PUBLICATION_DATE", "") or "").strip())
                        _append_unique(app_dates_other, pub, str(d.get("APPLICATION_DATE", "") or "").strip())

        # 4) publication_number/GUID 検索で日付が全く取れなかった場合、GUID 末尾8桁を発行日に代入
        for pub in pub_numbers:
            if pub_dates_exact.get(pub) or pub_dates_other.get(pub):
                continue
            g = str(guid_map.get(pub, "")).strip()
            if not g:
                continue
            digits = re.sub(r"[^0-9]", "", g)
            if len(digits) >= 8:
                tail = digits[-8:]
                try:
                    y, m, d_val = int(tail[:4]), int(tail[4:6]), int(tail[6:8])
                    if 1900 <= y <= 2100 and 1 <= m <= 12 and 1 <= d_val <= 31:
                        _append_unique(pub_dates_exact, pub, f"{y:04d}-{m:02d}-{d_val:02d}")
                except ValueError:
                    pass

        # 5) pub_date が未取得、または stages 2/3 で app_date が取れなかった場合、DWPI_ACCESSION_NUMBER 起点で再照会
        missing_pubs_dwpi = [
            pub for pub in pub_numbers
            if (
                not pub_dates_exact.get(pub, [])
                or not (app_dates_exact.get(pub, []) or app_dates_other.get(pub, []))
            )
            and str(dwpi_map.get(pub, "")).strip()
        ]
        missing_dwpi = _uniq([
            _normalize_dwpi_accession(str(dwpi_map.get(pub, "") or ""))
            for pub in missing_pubs_dwpi
            if _normalize_dwpi_accession(str(dwpi_map.get(pub, "") or ""))
        ])
        if missing_dwpi:
            dwpi_docs_by_key: dict[str, list[dict[str, Any]]] = {}
            for i in range(0, len(missing_dwpi), BATCH_SIZE):
                dchunk = missing_dwpi[i:i + BATCH_SIZE]
                docs = _search_pub_dates_by_dwpi_batch(session, api_key, dchunk)
                for d in docs:
                    dwpi = _normalize_dwpi_accession(str(d.get("DWPI_ACCESSION_NUMBER", "") or ""))
                    if not dwpi:
                        continue
                    dwpi_docs_by_key.setdefault(dwpi, []).append(d)

            for pub in missing_pubs_dwpi:
                dwpi = _normalize_dwpi_accession(str(dwpi_map.get(pub, "") or ""))
                if not dwpi:
                    continue
                for d in dwpi_docs_by_key.get(dwpi, []):
                    rec_pub = _normalize_pubnum(str(d.get("PUBLICATION_NUMBER", "") or ""))
                    if rec_pub == pub:
                        _append_unique(pub_dates_exact, pub, str(d.get("PUBLICATION_DATE", "") or "").strip())
                    else:
                        _append_unique(pub_dates_other, pub, str(d.get("PUBLICATION_DATE", "") or "").strip())
                    # application_date は DWPI 由来として別管理（国優先選択のため）
                    app_date_val = str(d.get("APPLICATION_DATE", "") or "").strip()
                    if app_date_val:
                        app_dates_dwpi.setdefault(pub, []).append((app_date_val, rec_pub))

    out: list[dict[str, Any]] = []
    for pub in pub_numbers:
        pub_date = _pick_date(pub_dates_exact.get(pub, []), pub_dates_other.get(pub, []))
        app_date = _pick_app_date(
            app_dates_exact.get(pub, []),
            app_dates_other.get(pub, []),
            app_dates_dwpi.get(pub, []),
            pub,
        )
        guid = guid_map.get(pub, "")
        dwpi = dwpi_map.get(pub, "")
        out.append(
            {
                "publication_number": pub,
                "guid": guid,
                "dwpi_accession_number": dwpi,
                "publication_date": pub_date,
                "application_date": app_date,
                "status": "FOUND" if (pub_date or app_date) else "NOT_FOUND",
            }
        )
    return out


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch PUBLICATION_DATE from PUBLICATION_NUMBER via Clarivate Patents Search API."
    )
    parser.add_argument(
        "--pub",
        action="append",
        required=True,
        help="Publication number (repeatable). Comma-separated values are also supported.",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print JSON output.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    api_key = os.environ.get(API_KEY_ENV, "").strip()
    if not api_key:
        print(f"ERROR: {API_KEY_ENV} is not set.", file=sys.stderr)
        return 2

    pubs = _split_pub_inputs(args.pub)
    if not pubs:
        print("ERROR: no valid publication numbers found.", file=sys.stderr)
        return 2

    try:
        rows = fetch_publication_dates(pubs, api_key)
    except requests.HTTPError as e:
        status = getattr(e.response, "status_code", "")
        body = getattr(e.response, "text", "")
        print(f"HTTP error {status}: {body}", file=sys.stderr)
        return 1
    except requests.RequestException as e:
        print(f"Request error: {e}", file=sys.stderr)
        return 1

    if args.pretty:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(rows, ensure_ascii=False))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
