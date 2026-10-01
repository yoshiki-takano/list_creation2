# -*- coding: utf-8 -*-
"""
Input: PUBLICATION_NUMBER (comma separated or repeated --pub)
Flow:
1) /patents/search で PUBLICATION_NUMBER -> GUID, DWPI_ACCESSION_NUMBER を取得
2) /patents/search で
   - PUBLICATION_NUMBER 起点に AUTHOR_ABSTRACTS
   - DWPI_ACCESSION_NUMBER 起点に AUTHOR_ABSTRACTS
3) /patents/document/json/ に GUID を投入し AUTHOR_ABSTRACTS を取得
"""

import argparse
import csv
import html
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


def normalize_pubnum(s: str) -> str:
    t = str(s or "").strip().upper()
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[^A-Z0-9]", "", t)
    return t


def split_pub_inputs(raw_items: list[str]) -> list[str]:
    out: list[str] = []
    for raw in raw_items:
        for part in re.split(r"[,\n\r\t;|]+", str(raw)):
            p = normalize_pubnum(part)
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
    """
    Search API のクエリ構築。
    - DWPI_ACCESSION_NUMBER が数字のみ1件なら EQ
    - それ以外は IN（comma-separated string）
    """
    cleaned = [str(v).strip() for v in values if str(v).strip()]

    if field == "DWPI_ACCESSION_NUMBER" and len(cleaned) == 1 and cleaned[0].isdigit():
        return {
            "QUERY": {
                "ALG": "SQL",
                "FIELD": field,
                "OP": "EQ",
                "VALUE": cleaned[0],
            },
            "FIELDS": fields,
            "LIMIT": 1000,
            "OFFSET": 0,
        }

    return {
        "QUERY": {
            "ALG": "SQL",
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
    """API 400/500 を値単位で隔離し、処理継続する。"""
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
            return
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


def fetch_base_from_publication(
    session: requests.Session,
    api_key: str,
    pub_numbers: list[str],
) -> list[dict[str, Any]]:
    fields = ["PUBLICATION_NUMBER", "DWPI_ACCESSION_NUMBER", "GUID"]
    return search_in_string_mode(session, api_key, "PUBLICATION_NUMBER", pub_numbers, fields)


def fetch_author_abstracts_by_publication(
    session: requests.Session,
    api_key: str,
    pub_numbers: list[str],
) -> list[dict[str, Any]]:
    # AUTHOR_ABSTRACTS は Search API の FIELDS では未サポートのため除外
    fields = ["PUBLICATION_NUMBER", "GUID", "DWPI_ACCESSION_NUMBER"]
    return search_in_string_mode(session, api_key, "PUBLICATION_NUMBER", pub_numbers, fields)


def fetch_author_abstracts_by_dwpi_accession(
    session: requests.Session,
    api_key: str,
    accessions: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    # AUTHOR_ABSTRACTS は Search API の FIELDS では未サポートのため除外
    fields = ["DWPI_ACCESSION_NUMBER", "GUID", "PUBLICATION_NUMBER"]
    return search_in_string_mode_tolerant(
        session=session,
        api_key=api_key,
        field="DWPI_ACCESSION_NUMBER",
        values=accessions,
        fields=fields,
    )


def fetch_document_author_abstracts_by_guid(
    session: requests.Session,
    api_key: str,
    guids: list[str],
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not guids:
        return out

    hdr = headers(api_key)
    for i in range(0, len(guids), DOC_BATCH_SIZE):
        chunk = guids[i:i + DOC_BATCH_SIZE]
        payload = {
            "GUIDS": chunk,
            "FIELDS": ["GUID", "AUTHOR_ABSTRACTS"],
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
                    "AUTHOR_ABSTRACTS": rec.get("AUTHOR_ABSTRACTS"),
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


def _collect_strings(node: Any) -> list[str]:
    out: list[str] = []
    if node is None:
        return out
    if isinstance(node, str):
        s = node.strip()
        if s:
            out.append(s)
        return out
    if isinstance(node, dict):
        for v in node.values():
            out.extend(_collect_strings(v))
        return out
    if isinstance(node, (list, tuple, set)):
        for x in node:
            out.extend(_collect_strings(x))
        return out
    s = str(node).strip()
    if s:
        out.append(s)
    return out


def _strip_xmlish_text(s: str) -> str:
    t = html.unescape(str(s or ""))
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _extract_author_abstract_text(author_abstracts: Any) -> str:
    """
    AUTHOR_ABSTRACTS から表示用テキストを抽出する。
    優先順: mat.en > docdb.en > orig.en > native.en
    """
    if not isinstance(author_abstracts, dict):
        vals = [_strip_xmlish_text(x) for x in _collect_strings(author_abstracts)]
        vals = [v for v in vals if v]
        return " | ".join(list(OrderedDict.fromkeys(vals)))

    preferred: list[str] = []

    # 優先順: mat > docdb > orig > native
    for key in ("mat", "docdb", "orig", "native"):
        node = author_abstracts.get(key)
        if isinstance(node, dict):
            en_text = node.get("en")
            if en_text:
                preferred.extend(_collect_strings(en_text))
                break  # 最初に見つかったものを使用

    if not preferred:
        preferred = _collect_strings(author_abstracts)

    cleaned = [_strip_xmlish_text(x) for x in preferred]
    cleaned = [c for c in cleaned if c]
    return " | ".join(list(OrderedDict.fromkeys(cleaned)))


def _get_country_code(pub_number: str) -> str:
    """公報番号から国コード（最初の2文字）を抽出する。"""
    return str(pub_number or "")[:2].upper() if pub_number else ""


def _get_priority_for_fallback(pub_number: str, target_country: str) -> tuple[int, int, str]:
    """
    フォールバック検索時の優先度を計算する。
    優先順: (同じ国か, 国コード優先度, 公報番号)
    
    返り値: (同じ国か (0=はい, 1=いいえ), 国コード優先度, 公報番号)
    """
    country = _get_country_code(pub_number)
    
    same_country = 0 if country == target_country else 1
    
    # 国コード優先度: 同じ国 > WO > EP > その他
    country_priority = {
        target_country: 0,  # 同じ国
        "WO": 1,
        "EP": 2,
    }
    country_prio = country_priority.get(country, 99)
    
    return (same_country, country_prio, pub_number)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pub",
        action="append",
        required=True,
        help="PUBLICATION_NUMBER (repeatable). Comma/semicolon/newline separated values are also accepted.",
    )
    parser.add_argument("--api-key", default=os.environ.get(API_KEY_ENV, ""))
    parser.add_argument("--out", default="author_abstracts_results.json")
    parser.add_argument("--out-csv", default="author_abstracts_results.csv")
    args = parser.parse_args()

    api_key = str(args.api_key or "").strip()
    if not api_key:
        print(f"ERROR: API key is empty. Set --api-key or env {API_KEY_ENV}.", file=sys.stderr)
        return 1

    pub_numbers = split_pub_inputs(args.pub)
    if not pub_numbers:
        print("ERROR: no valid PUBLICATION_NUMBER found.", file=sys.stderr)
        return 1

    with requests.Session() as s:
        # Step 1-a: base IDs
        base_docs = fetch_base_from_publication(s, api_key, pub_numbers)
        pub_to_base = index_by_key(base_docs, "PUBLICATION_NUMBER")

        # IDs for downstream
        guids = unique_keep_order([str(d.get("GUID", "")).strip() for d in base_docs])
        accessions = unique_keep_order([str(d.get("DWPI_ACCESSION_NUMBER", "")).strip() for d in base_docs])

        # Step 1-b: author abstracts via publication and via accession
        pub_abstract_docs = fetch_author_abstracts_by_publication(s, api_key, pub_numbers)
        acc_abstract_docs, failed_accessions = fetch_author_abstracts_by_dwpi_accession(s, api_key, accessions)

        pub_to_abstract = index_by_key(pub_abstract_docs, "PUBLICATION_NUMBER")
        acc_to_abstract = index_by_key(acc_abstract_docs, "DWPI_ACCESSION_NUMBER")

        # Step 2: document API by GUID
        guid_to_doc_abstracts = fetch_document_author_abstracts_by_guid(s, api_key, guids)

    # Merge view per publication number
    rows: list[dict[str, Any]] = []
    for pub in pub_numbers:
        base_list = pub_to_base.get(pub, [])
        if not base_list:
            rows.append(
                {
                    "PUBLICATION_NUMBER": pub,
                    "DWPI_ACCESSION_NUMBER": "",
                    "GUID": "",
                    "search_by_publication": [],
                    "search_by_dwpi_accession": [],
                    "document_by_guid": {},
                }
            )
            continue

        for b in base_list:
            guid = str(b.get("GUID", "")).strip()
            acc = str(b.get("DWPI_ACCESSION_NUMBER", "")).strip()
            rows.append(
                {
                    "PUBLICATION_NUMBER": pub,
                    "DWPI_ACCESSION_NUMBER": acc,
                    "GUID": guid,
                    "search_by_publication": pub_to_abstract.get(pub, []),
                    "search_by_dwpi_accession": acc_to_abstract.get(acc, []),
                    "document_by_guid": guid_to_doc_abstracts.get(guid, {}),
                }
            )

    out_payload = {
        "input_publication_numbers": pub_numbers,
        "counts": {
            "base_docs": len(base_docs),
            "pub_abstract_docs": len(pub_abstract_docs),
            "acc_abstract_docs": len(acc_abstract_docs),
            "failed_accessions": len(failed_accessions),
            "doc_guid_records": len(guid_to_doc_abstracts),
            "rows": len(rows),
        },
        "failed_accessions": failed_accessions,
        "rows": rows,
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out_payload, f, ensure_ascii=False, indent=2)

    csv_rows: list[dict[str, str]] = []
    for pub in pub_numbers:
        abstract_text = ""
        current_acc = None
        pub_country = _get_country_code(pub)
        
        for b in pub_to_base.get(pub, []):
            g = str(b.get("GUID", "")).strip()
            current_acc = str(b.get("DWPI_ACCESSION_NUMBER", "")).strip()
            rec = guid_to_doc_abstracts.get(g, {}) or {}
            aa = rec.get("AUTHOR_ABSTRACTS")
            abstract_text = _extract_author_abstract_text(aa)
            if abstract_text:
                break

        # abstract_text が空で、同じ accession を別のrow で探す（優先度順）
        if not abstract_text and current_acc:
            candidates = []
            for row_candidate in rows:
                if row_candidate.get("DWPI_ACCESSION_NUMBER") == current_acc:
                    if row_candidate.get("PUBLICATION_NUMBER") != pub:
                        candidates.append(row_candidate)
            
            if candidates:
                # 優先度でソート: (同じ国か, 国コード優先度, 公報番号)
                candidates.sort(
                    key=lambda rc: _get_priority_for_fallback(
                        rc.get("PUBLICATION_NUMBER", ""),
                        pub_country
                    )
                )
                
                for row_candidate in candidates:
                    g_candidate = row_candidate.get("GUID", "")
                    if g_candidate:
                        rec_candidate = guid_to_doc_abstracts.get(g_candidate, {}) or {}
                        aa_candidate = rec_candidate.get("AUTHOR_ABSTRACTS")
                        abstract_text = _extract_author_abstract_text(aa_candidate)
                        if abstract_text:
                            break

        csv_rows.append(
            {
                "PUBLICATION_NUMBER": pub,
                "ABSTRACT": abstract_text,
            }
        )

    with open(args.out_csv, "w", newline="", encoding="utf-8-sig") as f_csv:
        w = csv.DictWriter(f_csv, fieldnames=["PUBLICATION_NUMBER", "ABSTRACT"])
        w.writeheader()
        w.writerows(csv_rows)

    print(f"Done. Wrote: {args.out}")
    print(f"Done. Wrote CSV: {args.out_csv}")
    print(json.dumps(out_payload["counts"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
