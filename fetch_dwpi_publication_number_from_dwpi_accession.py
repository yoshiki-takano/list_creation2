# -*- coding: utf-8 -*-
"""
Fetch DWPI_PUBLICATION_NUMBER from DWPI_ACCESSION_NUMBER.

Usage examples:
  python fetch_dwpi_publication_number_from_dwpi_accession.py --acc 202153469K
  python fetch_dwpi_publication_number_from_dwpi_accession.py --acc 202153469K --acc 2023741474
  python fetch_dwpi_publication_number_from_dwpi_accession.py --acc 202153469K,2023741474 --pretty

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
API_KEY_ENV = "IP_DATA_API"
TIMEOUT = (10, 60)
BATCH_SIZE = 80


def _headers(api_key: str) -> dict[str, str]:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _uniq(values: list[str]) -> list[str]:
    return list(OrderedDict.fromkeys([v for v in values if v]))


def _normalize_dwpi_accession(text: str) -> str:
    s = str(text or "").strip().upper()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


def _normalize_dwpi_publication_number(text: str) -> str:
    s = str(text or "").strip().upper()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"_+$", "", s)
    return s


def _split_accession_inputs(raw_items: list[str]) -> list[str]:
    out: list[str] = []
    for raw in raw_items:
        for part in re.split(r"[,\n\r\t;|]+", str(raw)):
            acc = _normalize_dwpi_accession(part)
            if acc:
                out.append(acc)
    return _uniq(out)


def _post_with_retry(
    session: requests.Session,
    headers: dict[str, str],
    payload: dict[str, Any],
    attempts: int = 3,
) -> dict[str, Any]:
    delay = 1.0
    for i in range(1, attempts + 1):
        try:
            response = session.post(API_URL, headers=headers, json=payload, timeout=TIMEOUT)
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            retriable = status in (408, 429, 500, 502, 503, 504)
            if (not retriable) or (i == attempts):
                raise
            if status == 429:
                retry_after = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                wait = float(retry_after) if retry_after and str(retry_after).replace(".", "", 1).isdigit() else delay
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


def _build_payload(accessions: list[str]) -> dict[str, Any]:
    op = "EQ" if len(accessions) == 1 else "IN"
    value = accessions[0] if len(accessions) == 1 else ",".join(accessions)
    return {
        "QUERY": {
            "ALG": "BASIC",
            "FIELD": "DWPI_ACCESSION_NUMBER",
            "OP": op,
            "VALUE": value,
        },
        "FIELDS": ["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER"],
        "LIMIT": 1000,
        "OFFSET": 0,
    }


def _search_dwpi_publication_numbers_batch(
    session: requests.Session,
    api_key: str,
    accessions: list[str],
) -> list[dict[str, Any]]:
    payload = _build_payload(accessions)
    limit = int(payload["LIMIT"])
    out: list[dict[str, Any]] = []
    offset = 0
    while True:
        data = _post_with_retry(session, _headers(api_key), {**payload, "OFFSET": offset})
        docs = data.get("result", []) if isinstance(data, dict) else []
        if not isinstance(docs, list):
            break
        out.extend(docs)
        if len(docs) < limit:
            break
        offset += limit
    return out


def fetch_dwpi_publication_numbers(dwpi_accessions: list[str], api_key: str) -> list[dict[str, Any]]:
    accessions = _uniq([_normalize_dwpi_accession(x) for x in dwpi_accessions if _normalize_dwpi_accession(x)])
    if not accessions:
        return []

    publication_numbers_by_acc: dict[str, list[str]] = {acc: [] for acc in accessions}

    with requests.Session() as session:
        for i in range(0, len(accessions), BATCH_SIZE):
            chunk = accessions[i:i + BATCH_SIZE]
            docs = _search_dwpi_publication_numbers_batch(session, api_key, chunk)
            for doc in docs:
                acc = _normalize_dwpi_accession(str(doc.get("DWPI_ACCESSION_NUMBER", "") or ""))
                pub = _normalize_dwpi_publication_number(str(doc.get("DWPI_PUBLICATION_NUMBER", "") or ""))
                if not acc or not pub:
                    continue
                if acc in publication_numbers_by_acc and pub not in publication_numbers_by_acc[acc]:
                    publication_numbers_by_acc[acc].append(pub)

    out: list[dict[str, Any]] = []
    for acc in accessions:
        pubs = publication_numbers_by_acc.get(acc, [])
        out.append(
            {
                "dwpi_accession_number": acc,
                "dwpi_publication_numbers": pubs,
                "status": "FOUND" if pubs else "NOT_FOUND",
            }
        )
    return out


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch DWPI_PUBLICATION_NUMBER from DWPI_ACCESSION_NUMBER via Clarivate Patents Search API."
    )
    parser.add_argument(
        "--acc",
        action="append",
        required=True,
        help="DWPI accession number (repeatable). Comma-separated values are also supported.",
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

    accessions = _split_accession_inputs(args.acc)
    if not accessions:
        print("ERROR: no valid DWPI accession numbers were provided.", file=sys.stderr)
        return 2

    try:
        result = fetch_dwpi_publication_numbers(accessions, api_key)
    except requests.HTTPError as e:
        status = getattr(e.response, "status_code", None)
        text = getattr(e.response, "text", "")
        print(f"HTTP ERROR {status}: {text}", file=sys.stderr)
        return 1
    except requests.RequestException as e:
        print(f"REQUEST ERROR: {e}", file=sys.stderr)
        return 1

    if args.pretty:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())