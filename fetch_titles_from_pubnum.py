# -*- coding: utf-8 -*-
"""
Input: PUBLICATION_NUMBER
Flow:
1) /patents/search で PUBLICATION_NUMBER -> GUID を取得
2) /patents/document/json/ で GUID -> TITLES を取得
3) JSON で保存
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


def search_pub_to_guid_tolerant(
    session: requests.Session,
    api_key: str,
    pub_numbers: list[str],
    split_size: int = SEARCH_BATCH_SIZE,
) -> tuple[list[dict[str, Any]], list[str]]:
    """400/500 を値単位で隔離しつつ PUBLICATION_NUMBER -> GUID を取得する。"""
    cleaned = [str(v).strip() for v in pub_numbers if str(v).strip()]
    if not cleaned:
        return [], []

    docs: list[dict[str, Any]] = []
    bad_values: list[str] = []
    hdr = headers(api_key)
    fields = ["PUBLICATION_NUMBER", "GUID"]

    def _fetch_chunk(chunk: list[str]) -> None:
        if not chunk:
            return

        payload = {
            "QUERY": {
                "ALG": "SQL",
                "FIELD": "PUBLICATION_NUMBER",
                "OP": "IN",
                "VALUE": ",".join(chunk),
            },
            "FIELDS": fields,
            "LIMIT": 1000,
            "OFFSET": 0,
        }

        try:
            j = _post_with_retry(
                session=session,
                url=SEARCH_API_URL,
                hdr=hdr,
                payload=payload,
                label=f"SEARCH PUBLICATION_NUMBER size={len(chunk)}",
            )
            part = j.get("result", []) or []
            if isinstance(part, list):
                docs.extend(part)
            return
        except RuntimeError as e:
            msg = str(e)
            recoverable = (" HTTP error 400:" in msg) or (" HTTP error 500:" in msg)
            if (not recoverable) or len(chunk) == 1:
                if len(chunk) == 1:
                    bad_values.append(chunk[0])
                    return
                raise

            mid = len(chunk) // 2
            _fetch_chunk(chunk[:mid])
            _fetch_chunk(chunk[mid:])

    for i in range(0, len(cleaned), max(1, int(split_size))):
        _fetch_chunk(cleaned[i:i + max(1, int(split_size))])

    return docs, unique_keep_order(bad_values)


def _to_text_list(value: Any) -> list[str]:
    out: list[str] = []
    if value is None:
        return out
    if isinstance(value, str):
        s = value.strip()
        return [s] if s else []
    if isinstance(value, (list, tuple, set)):
        for x in value:
            out.extend(_to_text_list(x))
        return out
    if isinstance(value, dict):
        # dict 直下の文字列も救済
        for v in value.values():
            out.extend(_to_text_list(v))
        return out
    s = str(value).strip()
    return [s] if s else []


def _pick_lang_text(node: Any, lang_preferred: str = "en") -> list[str]:
    """言語ノードから preferred lang を優先して値を取り出す。"""
    if node is None:
        return []
    if isinstance(node, dict):
        if lang_preferred in node:
            vals = _to_text_list(node.get(lang_preferred))
            if vals:
                return vals
        # en が無い場合の救済（順序保持）
        out: list[str] = []
        for v in node.values():
            out.extend(_to_text_list(v))
        return out
    return _to_text_list(node)


def _format_titles_cell(titles_value: Any, title_first_value: Any = None) -> str:
    """
    タイトル採用順:
    1) TITLE_FIRST (TITLES.TEXT)
    2) TITLES.orig.en
    3) TITLES.mat.en
    4) TITLES.docdb.en
    5) TITLES.native.en
    """
    candidates: list[str] = []

    # 1) TITLE_FIRST 優先
    candidates.extend(_to_text_list(title_first_value))

    # 2) TITLES ノード優先順（各ノードで en 優先）
    if isinstance(titles_value, dict):
        for key in ("orig", "mat", "docdb", "native"):
            if key in titles_value:
                candidates.extend(_pick_lang_text(titles_value.get(key), lang_preferred="en"))
    else:
        # TITLES が dict でない場合の救済
        candidates.extend(_to_text_list(titles_value))

    uniq = unique_keep_order([c for c in candidates if c])
    return uniq[0] if uniq else ""


def fetch_titles_by_guid(
    session: requests.Session,
    api_key: str,
    guids: list[str],
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not guids:
        return out

    hdr = headers(api_key)
    cleaned = unique_keep_order([str(g).strip() for g in guids if str(g).strip()])

    for i in range(0, len(cleaned), DOC_BATCH_SIZE):
        chunk = cleaned[i:i + DOC_BATCH_SIZE]
        payload = {
            "GUIDS": chunk,
            "FIELDS": ["GUID", "TITLES", "TITLES.TEXT"],
        }
        j = _post_with_retry(
            session=session,
            url=DOC_API_URL,
            hdr=hdr,
            payload=payload,
            label=f"DOC TITLES batch {i // DOC_BATCH_SIZE + 1}",
        )
        res = j.get("results", {}) or {}
        if not isinstance(res, dict):
            continue

        for g, rec in res.items():
            if not isinstance(rec, dict):
                rec = {}
            titles_raw = rec.get("TITLES")
            titles_text_raw = rec.get("TITLES.TEXT")
            if titles_raw is None and titles_text_raw is not None:
                titles_raw = titles_text_raw
            out[str(g)] = {
                "TITLES": titles_raw,
                "TITLE_FIRST": _format_titles_cell(titles_raw, titles_text_raw),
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
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pub",
        action="append",
        required=True,
        help="PUBLICATION_NUMBER (repeatable). Comma/semicolon/newline separated values are also accepted.",
    )
    parser.add_argument("--api-key", default=os.environ.get(API_KEY_ENV, ""))
    parser.add_argument("--out", default="titles_from_pubnum.json")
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
        search_docs, bad_pub_numbers = search_pub_to_guid_tolerant(s, api_key, pub_numbers)
        pub_to_docs = index_by_key(search_docs, "PUBLICATION_NUMBER")

        guids = unique_keep_order([str(d.get("GUID", "")).strip() for d in search_docs])
        guid_to_titles = fetch_titles_by_guid(s, api_key, guids)

    rows: list[dict[str, Any]] = []
    for pub in pub_numbers:
        hits = pub_to_docs.get(pub, [])
        if not hits:
            rows.append(
                {
                    "PUBLICATION_NUMBER": pub,
                    "GUID": "",
                    "TITLE_FIRST": "",
                    "TITLES": None,
                }
            )
            continue

        for d in hits:
            guid = str(d.get("GUID", "")).strip()
            title_info = guid_to_titles.get(guid, {})
            rows.append(
                {
                    "PUBLICATION_NUMBER": pub,
                    "GUID": guid,
                    "TITLE_FIRST": title_info.get("TITLE_FIRST", ""),
                    "TITLES": title_info.get("TITLES"),
                }
            )

    payload = {
        "input_publication_numbers": pub_numbers,
        "counts": {
            "search_docs": len(search_docs),
            "guids": len(guids),
            "titles_records": len(guid_to_titles),
            "bad_pub_numbers": len(bad_pub_numbers),
            "rows": len(rows),
        },
        "bad_pub_numbers": bad_pub_numbers,
        "rows": rows,
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"Done. Wrote: {args.out}")
    print(json.dumps(payload["counts"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
