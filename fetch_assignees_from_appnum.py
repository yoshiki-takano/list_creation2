# -*- coding: utf-8 -*-
"""
Input: APPLICATION_NUMBER (comma separated or repeated --app)
Flow:
1) /patents/search で APPLICATION_NUMBER -> PUBLICATION_NUMBER, GUID,
   DWPI_ACCESSION_NUMBER, ASSIGNEE_NAME, DWPI_ASSIGNEE_NAME を取得
2) 取得した DWPI_ACCESSION_NUMBER 起点で再度 ASSIGNEE_NAME を補完
3) /patents/document/json/ に GUID を投入し
   DWPI_ASSIGNEES, ASSIGNEE_NAMES, ASSIGNEES_ORIGINAL を取得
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

SEARCH_API_URL = "https://api.clarivate.com/patents/search"
DOC_API_URL = "https://api.clarivate.com/patents/document/json/"
API_KEY_ENV = "IP_DATA_API"

TIMEOUT = (10, 60)
SEARCH_BATCH_SIZE = 80
DOC_BATCH_SIZE = 40


def headers(api_key: str) -> dict[str, str]:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def unique_keep_order(values: list[str]) -> list[str]:
    return list(OrderedDict.fromkeys([v for v in values if v]))


def normalize_appnum(s: str) -> str:
    t = str(s or "").strip().upper()
    t = re.sub(r"\s+", "", t)
    return t


def split_app_inputs(raw_items: list[str]) -> list[str]:
    out: list[str] = []
    for raw in raw_items:
        for part in re.split(r"[,\n\r\t;|]+", str(raw)):
            p = normalize_appnum(part)
            if p:
                out.append(p)
    return unique_keep_order(out)


def _post_with_retry(
    session: requests.Session,
    url: str,
    hdr: dict[str, str],
    payload: dict[str, Any],
    label: str,
    attempts: int = 3,
) -> dict[str, Any]:
    delay = 1.0
    for i in range(1, attempts + 1):
        try:
            r = session.post(url, headers=hdr, json=payload, timeout=TIMEOUT)
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            retriable = status in (408, 429, 500, 502, 503, 504)
            if (not retriable) or (i == attempts):
                raise RuntimeError(f"{label} HTTP error {status}: {e}") from e
            if status == 429:
                ra = (getattr(e.response, "headers", {}) or {}).get("Retry-After")
                wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                time.sleep(wait)
            else:
                time.sleep(delay)
            delay *= 2
        except requests.RequestException as e:
            if i == attempts:
                raise RuntimeError(f"{label} request error: {e}") from e
            time.sleep(delay)
            delay *= 2
    return {}


def _build_search_payload(field: str, values: list[str], fields: list[str]) -> dict[str, Any]:
    cleaned = [str(v).strip() for v in values if str(v).strip()]
    return {
        "QUERY": {
            "ALG": "BASIC",
            "FIELD": field,
            "OP": "IN",
            "VALUE": ",".join(cleaned),
        },
        "FIELDS": fields,
        "LIMIT": 1000,
        "OFFSET": 0,
    }


def _search_all_pages(
    session: requests.Session,
    hdr: dict[str, str],
    payload: dict[str, Any],
    label: str,
) -> list[dict[str, Any]]:
    """LIMIT 件に達する間 OFFSET を進めて全件取得する。"""
    out: list[dict[str, Any]] = []
    limit = int(payload.get("LIMIT", 1000))
    offset = 0
    while True:
        j = _post_with_retry(
            session=session,
            url=SEARCH_API_URL,
            hdr=hdr,
            payload={**payload, "OFFSET": offset},
            label=label,
        )
        docs = j.get("result", []) or []
        if not isinstance(docs, list):
            break
        out.extend(docs)
        if len(docs) < limit:
            break
        offset += limit
    return out


def search_in_string_mode(
    session: requests.Session,
    api_key: str,
    field: str,
    values: list[str],
    fields: list[str],
    batch_size: int = SEARCH_BATCH_SIZE,
) -> list[dict[str, Any]]:
    if not values:
        return []

    out: list[dict[str, Any]] = []
    hdr = headers(api_key)

    for i in range(0, len(values), batch_size):
        chunk = values[i:i + batch_size]
        payload = _build_search_payload(field=field, values=chunk, fields=fields)
        out.extend(
            _search_all_pages(
                session, hdr, payload, f"SEARCH {field} batch {i // batch_size + 1}"
            )
        )
    return out


def search_in_string_mode_tolerant(
    session: requests.Session,
    api_key: str,
    field: str,
    values: list[str],
    fields: list[str],
    split_size: int = SEARCH_BATCH_SIZE,
) -> tuple[list[dict[str, Any]], list[str]]:
    """API 400/500 を値単位で隔離し、処理継続する。戻り値: (docs, failed_values)"""
    cleaned = [str(v).strip() for v in values if str(v).strip()]
    if not cleaned:
        return [], []

    docs: list[dict[str, Any]] = []
    failed_values: list[str] = []
    hdr = headers(api_key)

    def _fetch_chunk(chunk: list[str]) -> None:
        if not chunk:
            return
        payload = _build_search_payload(field=field, values=chunk, fields=fields)
        try:
            part = _search_all_pages(
                session, hdr, payload, f"SEARCH {field} tolerant size={len(chunk)}"
            )
            docs.extend(part)
        except RuntimeError as e:
            msg = str(e)
            recoverable = (" HTTP error 400:" in msg) or (" HTTP error 500:" in msg)
            if (not recoverable) or len(chunk) == 1:
                if len(chunk) == 1:
                    failed_values.append(chunk[0])
                    return
                raise
            mid = len(chunk) // 2
            _fetch_chunk(chunk[:mid])
            _fetch_chunk(chunk[mid:])

    for i in range(0, len(cleaned), max(1, int(split_size))):
        _fetch_chunk(cleaned[i:i + max(1, int(split_size))])

    return docs, unique_keep_order(failed_values)


def fetch_by_application_number(
    session: requests.Session,
    api_key: str,
    app_numbers: list[str],
) -> list[dict[str, Any]]:
    """APPLICATION_NUMBER 検索で ASSIGNEE_NAME 等を一括取得する。"""
    fields = [
        "APPLICATION_NUMBER",
        "PUBLICATION_NUMBER",
        "GUID",
        "DWPI_ACCESSION_NUMBER",
        "ASSIGNEE_NAME",
        "DWPI_ASSIGNEE_NAME",
    ]
    return search_in_string_mode(session, api_key, "APPLICATION_NUMBER", app_numbers, fields)


def fetch_assignee_by_dwpi_accession(
    session: requests.Session,
    api_key: str,
    accessions: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """DWPI_ACCESSION_NUMBER 経由で ASSIGNEE_NAME を補完取得する。"""
    fields = [
        "DWPI_ACCESSION_NUMBER",
        "APPLICATION_NUMBER",
        "PUBLICATION_NUMBER",
        "ASSIGNEE_NAME",
        "DWPI_ASSIGNEE_NAME",
        "GUID",
    ]
    return search_in_string_mode_tolerant(
        session=session,
        api_key=api_key,
        field="DWPI_ACCESSION_NUMBER",
        values=accessions,
        fields=fields,
    )


def fetch_document_assignees_by_guid(
    session: requests.Session,
    api_key: str,
    guids: list[str],
) -> dict[str, dict[str, Any]]:
    """Document API から GUID ごとに出願人情報を取得する。"""
    out: dict[str, dict[str, Any]] = {}
    if not guids:
        return out

    hdr = headers(api_key)
    for i in range(0, len(guids), DOC_BATCH_SIZE):
        chunk = guids[i:i + DOC_BATCH_SIZE]
        payload = {
            "GUIDS": chunk,
            "FIELDS": ["GUID", "DWPI_ASSIGNEES", "ASSIGNEE_NAMES", "ASSIGNEES_ORIGINAL"],
        }
        j = _post_with_retry(
            session=session,
            url=DOC_API_URL,
            hdr=hdr,
            payload=payload,
            label=f"DOC GUID batch {i // DOC_BATCH_SIZE + 1}",
        )
        res = j.get("results", {}) or {}
        if isinstance(res, dict):
            for g, rec in res.items():
                if not isinstance(rec, dict):
                    rec = {}
                out[str(g)] = {
                    "DWPI_ASSIGNEES": rec.get("DWPI_ASSIGNEES"),
                    "ASSIGNEE_NAMES": rec.get("ASSIGNEE_NAMES"),
                    "ASSIGNEES_ORIGINAL": rec.get("ASSIGNEES_ORIGINAL"),
                }
    return out


def index_by_key(docs: list[dict[str, Any]], key: str) -> dict[str, list[dict[str, Any]]]:
    m: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        k = str(d.get(key, "")).strip()
        if not k:
            continue
        m.setdefault(k, []).append(d)
    return m


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch ASSIGNEE_NAME from APPLICATION_NUMBER via Clarivate Patents API."
    )
    parser.add_argument(
        "--app",
        action="append",
        required=True,
        help="APPLICATION_NUMBER (repeatable). Comma/semicolon/newline separated values are also accepted.",
    )
    parser.add_argument("--api-key", default=os.environ.get(API_KEY_ENV, ""))
    parser.add_argument("--out", default="assignees_from_appnum.json")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON to stdout as well.")
    args = parser.parse_args()

    api_key = str(args.api_key or "").strip()
    if not api_key:
        print(f"ERROR: API key is empty. Set --api-key or env {API_KEY_ENV}.", file=sys.stderr)
        return 1

    app_numbers = split_app_inputs(args.app)
    if not app_numbers:
        print("ERROR: no valid APPLICATION_NUMBER found.", file=sys.stderr)
        return 1

    print(f"Processing {len(app_numbers)} application number(s) ...")

    with requests.Session() as s:
        # Step 1: APPLICATION_NUMBER 検索
        app_docs = fetch_by_application_number(s, api_key, app_numbers)

        # 後続で使う ID を収集
        guids = unique_keep_order([str(d.get("GUID", "")).strip() for d in app_docs])
        accessions = unique_keep_order(
            [str(d.get("DWPI_ACCESSION_NUMBER", "")).strip() for d in app_docs]
        )

        # Step 2: DWPI_ACCESSION_NUMBER 経由で補完
        acc_assignee_docs, failed_accessions = fetch_assignee_by_dwpi_accession(
            s, api_key, accessions
        )

        # Step 3: Document API で GUID ごとの出願人を取得
        guid_to_doc_assignees = fetch_document_assignees_by_guid(s, api_key, guids)

    app_to_docs = index_by_key(app_docs, "APPLICATION_NUMBER")
    acc_to_assignee = index_by_key(acc_assignee_docs, "DWPI_ACCESSION_NUMBER")

    # アプリケーション番号ごとにマージした出力を作成
    rows: list[dict[str, Any]] = []
    for app in app_numbers:
        matched = app_to_docs.get(app, [])
        if not matched:
            rows.append(
                {
                    "APPLICATION_NUMBER": app,
                    "PUBLICATION_NUMBER": "",
                    "DWPI_ACCESSION_NUMBER": "",
                    "GUID": "",
                    "search_by_application": [],
                    "search_by_dwpi_accession": [],
                    "document_by_guid": {},
                }
            )
            continue

        for b in matched:
            guid = str(b.get("GUID", "")).strip()
            acc = str(b.get("DWPI_ACCESSION_NUMBER", "")).strip()
            pub = str(b.get("PUBLICATION_NUMBER", "")).strip()
            rows.append(
                {
                    "APPLICATION_NUMBER": app,
                    "PUBLICATION_NUMBER": pub,
                    "DWPI_ACCESSION_NUMBER": acc,
                    "GUID": guid,
                    "search_by_application": [b],
                    "search_by_dwpi_accession": acc_to_assignee.get(acc, []),
                    "document_by_guid": guid_to_doc_assignees.get(guid, {}),
                }
            )

    out_payload = {
        "input_application_numbers": app_numbers,
        "counts": {
            "app_docs": len(app_docs),
            "acc_assignee_docs": len(acc_assignee_docs),
            "failed_accessions": len(failed_accessions),
            "doc_guid_records": len(guid_to_doc_assignees),
            "rows": len(rows),
        },
        "failed_accessions": failed_accessions,
        "rows": rows,
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out_payload, f, ensure_ascii=False, indent=2)

    print(f"Done. Wrote: {args.out}")
    if args.pretty:
        print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(out_payload["counts"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
