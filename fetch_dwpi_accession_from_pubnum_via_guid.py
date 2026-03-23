"""
fetch_dwpi_accession_from_pubnum_via_guid.py
--------------------------------------------
1) patents/search で PUBLICATION_NUMBER から GUID を取得
2) patents/document/json で GUID から DWPI_ACCESSION_NUMBER を取得

使い方:
    python fetch_dwpi_accession_from_pubnum_via_guid.py --pub CN116457204B --pub TWI874294B
    python fetch_dwpi_accession_from_pubnum_via_guid.py --pub CN116457204B --out result.json

前提:
    環境変数 IP_DATA_API に API キーを設定しておくこと。
"""

import argparse
import json
import os
import sys
import time

import requests

SEARCH_API_URL = "https://api.clarivate.com/patents/search"
DOC_API_URL = "https://api.clarivate.com/patents/document/json/"
TIMEOUT = 60
SEARCH_LIMIT = 1000
DOC_BATCH_SIZE = 40


def _headers(api_key: str) -> dict:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _normalize_pubnums(pub_numbers: list[str]) -> list[str]:
    return [str(p).strip().upper() for p in pub_numbers if str(p).strip()]


def fetch_guid_by_pub_numbers(pub_numbers: list[str], api_key: str) -> dict[str, str]:
    """patents/search で PUBLICATION_NUMBER -> GUID を取得する。"""
    cleaned = _normalize_pubnums(pub_numbers)
    if not cleaned:
        return {}

    payload = {
        "QUERY": {
            "ALG": "SQL",
            "FIELD": "PUBLICATION_NUMBER",
            "OP": "IN",
            "VALUE": cleaned,
        },
        "FIELDS": ["PUBLICATION_NUMBER", "GUID"],
        "LIMIT": SEARCH_LIMIT,
        "OFFSET": 0,
    }

    found: dict[str, str] = {}

    with requests.Session() as session:
        headers = _headers(api_key) | {
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
        }

        offset = 0
        while True:
            payload["OFFSET"] = offset
            response = session.post(SEARCH_API_URL, headers=headers, json=payload, timeout=TIMEOUT)
            response.raise_for_status()
            data = response.json()

            docs = data.get("result", [])
            if not isinstance(docs, list):
                docs = []

            for doc in docs:
                pub = str(doc.get("PUBLICATION_NUMBER", "")).strip().upper()
                guid = str(doc.get("GUID", "")).strip()
                if pub and guid and pub not in found:
                    found[pub] = guid

            if len(docs) < SEARCH_LIMIT:
                break
            offset += SEARCH_LIMIT

    return found


def fetch_dwpi_by_guids(guids: list[str], api_key: str) -> dict[str, str]:
    """patents/document/json で GUID -> DWPI_ACCESSION_NUMBER を取得する。"""
    cleaned = [str(g).strip() for g in guids if str(g).strip()]
    if not cleaned:
        return {}

    found: dict[str, str] = {}

    with requests.Session() as session:
        headers = _headers(api_key)
        total = len(cleaned)

        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = cleaned[i : i + DOC_BATCH_SIZE]
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "DWPI_ACCESSION_NUMBER"],
            }

            attempts = 3
            delay = 1.0
            for a in range(1, attempts + 1):
                try:
                    response = session.post(DOC_API_URL, headers=headers, json=payload, timeout=TIMEOUT)
                    response.raise_for_status()
                    data = response.json()

                    results = data.get("results", {}) or {}
                    if not isinstance(results, dict):
                        results = {}

                    for guid_key, rec in results.items():
                        guid = str(guid_key).strip()
                        dwpi = str((rec or {}).get("DWPI_ACCESSION_NUMBER", "")).strip()
                        if guid:
                            found[guid] = dwpi
                    break

                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    if (not retriable) or (a == attempts):
                        raise
                    if status == 429:
                        retry_after = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(retry_after) if retry_after and str(retry_after).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                    else:
                        time.sleep(delay)
                    delay *= 2
                except requests.RequestException:
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2

    return found


def run_pipeline(pub_numbers: list[str], api_key: str) -> list[dict]:
    """publication_number -> guid -> dwpi_accession_number の2段階取得を実行する。"""
    cleaned_pubnums = _normalize_pubnums(pub_numbers)
    if not cleaned_pubnums:
        return []

    pub_to_guid = fetch_guid_by_pub_numbers(cleaned_pubnums, api_key)

    unique_guids = []
    seen = set()
    for pub in cleaned_pubnums:
        guid = pub_to_guid.get(pub, "")
        if guid and guid not in seen:
            unique_guids.append(guid)
            seen.add(guid)

    guid_to_dwpi = fetch_dwpi_by_guids(unique_guids, api_key)

    rows = []
    for pub in cleaned_pubnums:
        guid = pub_to_guid.get(pub, "")
        rows.append(
            {
                "publication_number": pub,
                "guid": guid,
                "dwpi_accession_number": guid_to_dwpi.get(guid, "") if guid else "",
            }
        )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(
        description="PUBLICATION_NUMBER から GUID を取得し、さらに DWPI_ACCESSION_NUMBER を取得する"
    )
    parser.add_argument(
        "--pub",
        dest="pub_numbers",
        action="append",
        required=True,
        metavar="PUB_NUMBER",
        help="公報番号（複数指定可）",
    )
    parser.add_argument(
        "--out",
        dest="output_path",
        default=None,
        metavar="FILE",
        help="結果を書き出すJSONファイル（省略時は標準出力）",
    )
    args = parser.parse_args()

    api_key = os.environ.get("IP_DATA_API", "").strip()
    if not api_key:
        print("ERROR: 環境変数 IP_DATA_API が設定されていません。", file=sys.stderr)
        sys.exit(1)

    rows = run_pipeline(args.pub_numbers, api_key)

    if args.output_path:
        with open(args.output_path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
        print(f"結果を {args.output_path} に保存しました。")
    else:
        print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
