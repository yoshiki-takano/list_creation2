"""
fetch_dwpi_accession_from_pubnum.py
-----------------------------------
patents/search API を使って、公報番号 (PUBLICATION_NUMBER) から DWPI_ACCESSION_NUMBER を取得する。

使い方:
    python fetch_dwpi_accession_from_pubnum.py --pub US11234567B2 --pub JP7012345B2
    python fetch_dwpi_accession_from_pubnum.py --pub US11234567B2 --pub JP7012345B2 --out result.json

環境変数 IP_DATA_API に API キーをセットしておくこと。
"""

import argparse
import json
import os
import sys

import requests

API_URL = "https://api.clarivate.com/patents/search"
TIMEOUT = 60


def _headers(api_key: str) -> dict:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def fetch_dwpi_accession(pub_numbers: list[str], api_key: str) -> list[dict]:
    """
    公報番号のリストを patents/search に投げて、
    PUBLICATION_NUMBER と DWPI_ACCESSION_NUMBER のペアを返す。

    戻り値:
        [{"publication_number": "US11234567B2", "dwpi_accession_number": "..."}, ...]
        DWPI_ACCESSION_NUMBER が取得できなかった番号は dwpi_accession_number が空文字になる。
    """
    if not pub_numbers:
        return []

    payload = {
        "QUERY": {
            "ALG": "SQL",
            "FIELD": "PUBLICATION_NUMBER",
            "OP": "IN",
            "VALUE": [str(p).strip().upper() for p in pub_numbers if str(p).strip()],
        },
        "FIELDS": ["PUBLICATION_NUMBER", "DWPI_ACCESSION_NUMBER"],
        "LIMIT": 1000,
        "OFFSET": 0,
    }

    with requests.Session() as session:
        hdr = _headers(api_key) | {
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
        }
        response = session.post(API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
        response.raise_for_status()
        data = response.json()

    # API レスポンスから PUBLICATION_NUMBER -> DWPI_ACCESSION_NUMBER を収集
    found: dict[str, str] = {}
    for doc in data.get("result", []):
        pub = str(doc.get("PUBLICATION_NUMBER", "")).strip().upper()
        dwpi = str(doc.get("DWPI_ACCESSION_NUMBER", "")).strip()
        if pub:
            found[pub] = dwpi

    # 入力順を保持して結果を組み立てる
    results = []
    for pn in pub_numbers:
        key = str(pn).strip().upper()
        results.append({
            "publication_number": key,
            "dwpi_accession_number": found.get(key, ""),
        })

    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="patents/search API で公報番号から DWPI_ACCESSION_NUMBER を取得する"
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
        help="結果を保存する JSON ファイルパス（省略時は標準出力）",
    )
    args = parser.parse_args()

    api_key = os.environ.get("IP_DATA_API", "").strip()
    if not api_key:
        print("ERROR: 環境変数 IP_DATA_API が設定されていません。", file=sys.stderr)
        sys.exit(1)

    results = fetch_dwpi_accession(args.pub_numbers, api_key)

    if args.output_path:
        with open(args.output_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"結果を {args.output_path} に保存しました。")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
