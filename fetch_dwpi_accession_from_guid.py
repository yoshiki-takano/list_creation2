"""
fetch_dwpi_accession_from_guid.py
---------------------------------
patents/document/json API を使って、GUID から DWPI_ACCESSION_NUMBER を取得する。

使い方:
    python fetch_dwpi_accession_from_guid.py --guid "GUID1" --guid "GUID2"
    python fetch_dwpi_accession_from_guid.py --guid "GUID1" --guid "GUID2" --out result.json

環境変数 IP_DATA_API に API キーをセットしておくこと。
"""

import argparse
import json
import os
import sys
import time

import requests

DOC_API_URL = "https://api.clarivate.com/patents/document/json/"
TIMEOUT = 60
DOC_BATCH_SIZE = 40  # 1バッチのGUID件数


def _headers(api_key: str) -> dict:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def fetch_dwpi_accession_from_guid(guids: list[str], api_key: str) -> list[dict]:
    """
    GUIDのリストを patents/document/json に投げて、
    GUID と DWPI_ACCESSION_NUMBER のペアを返す。

    戻り値:
        [{"guid": "...", "dwpi_accession_number": "..."}, ...]
        DWPI_ACCESSION_NUMBER が取得できなかった GUID は dwpi_accession_number が空文字になる。
    """
    guids = [str(g).strip() for g in guids if str(g).strip()]
    if not guids:
        return []

    found: dict[str, str] = {}

    with requests.Session() as session:
        hdr = _headers(api_key)
        total = len(guids)

        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = guids[i : i + DOC_BATCH_SIZE]
            bidx = i // DOC_BATCH_SIZE + 1
            bt = (total + DOC_BATCH_SIZE - 1) // DOC_BATCH_SIZE

            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "DWPI_ACCESSION_NUMBER"],
            }

            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    print(f"POST batch {bidx}/{bt} try {a}/{attempts} (size={len(chunk)})")
                    response = session.post(
                        DOC_API_URL, headers=hdr, json=payload, timeout=TIMEOUT
                    )
                    response.raise_for_status()
                    data = response.json()

                    results = data.get("results", {}) or {}
                    if not isinstance(results, dict):
                        print(
                            f"[WARN] batch {bidx}/{bt}: unexpected results type={type(results)}, treating as empty"
                        )
                        results = {}

                    for guid_key, rec in results.items():
                        dwpi = str(rec.get("DWPI_ACCESSION_NUMBER", "")).strip()
                        found[guid_key] = dwpi

                    print(f"OK batch {bidx}/{bt}: got {len(results)} records (cum={len(found)})")
                    break

                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    print(f"NG batch {bidx}/{bt} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:
                        raise
                    if status == 429:
                        ra = (
                            getattr(e.response, "headers", None) or {}
                        ).get("Retry-After")
                        wait = (
                            float(ra)
                            if ra and str(ra).replace(".", "", 1).isdigit()
                            else delay
                        )
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay)
                        delay *= 2

                except requests.RequestException as e:
                    print(f"NG batch {bidx}/{bt} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2

    # 入力順を保持して結果を組み立てる
    results = []
    for guid in guids:
        results.append(
            {
                "guid": guid,
                "dwpi_accession_number": found.get(guid, ""),
            }
        )

    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="patents/document/json API で GUID から DWPI_ACCESSION_NUMBER を取得する"
    )
    parser.add_argument(
        "--guid",
        dest="guids",
        action="append",
        required=True,
        metavar="GUID",
        help="GUID（複数指定可）",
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

    results = fetch_dwpi_accession_from_guid(args.guids, api_key)

    if args.output_path:
        with open(args.output_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"結果を {args.output_path} に保存しました。")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
