# dwpi_family_client.py
# -*- coding: utf-8 -*-
# python dwpi_family_client.py --acc 2013F51294 2008N95044 --out test.csv

from __future__ import annotations

import os
import json
from typing import Iterable, List, Tuple, Dict, Optional

import requests
import pandas as pd


API_URL = "https://api.clarivate.com/patents/search"  # ★末尾スラ無し
DEFAULT_TIMEOUT = (10, 90)  # (connect, read)


def _chunked(seq: Iterable[str], n: int) -> List[List[str]]:
    """シーケンスを n 件ずつのバッチに分割。"""
    lst = list(seq)
    return [lst[i:i + n] for i in range(0, len(lst), n)]


def _normalize_pub_id(v: object) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    # 末尾に '_' が付くケースに対処
    while s.endswith("_"):
        s = s[:-1]
    return s or None


def _post_sql_in(
    api_key: str,
    field: str,
    values: List[str],
    fields: List[str],
    limit: int = 10000,
    offset: int = 0,
    timeout: Tuple[int, int] = DEFAULT_TIMEOUT,
) -> dict:
    """SQL ALG で IN クエリを投げる（低レベル）。"""
    if not values:
        raise ValueError("values が空です。検索対象がありません。")

    # 正規化：文字列化 → strip → 空要素除去
    norm_values = []
    for v in values:
        s = str(v).strip()
        if s:
            norm_values.append(s)
    if not norm_values:
        raise ValueError("正規化結果が空です。全て空白または空文字でした。")

    value_str = ",".join(norm_values)

    headers = {
        "accept": "application/json",
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
    }
    payload = {
        "QUERY": {
            "ALG": "SQL",
            "FIELD": field,
            "OP": "IN",
            "VALUE": value_str, # ",".join(map(str, values)), # 
        },
        "FIELDS": fields,
        "LIMIT": limit,
        "OFFSET": offset,
    }
    r = requests.post(API_URL, headers=headers, json=payload, timeout=timeout)
    r.raise_for_status()
    return r.json()


def search_dwpi_publications_by_accessions(
    api_key: str,
    accession_numbers: List[str],
    batch_size: int = 200,
    timeout: Tuple[int, int] = DEFAULT_TIMEOUT,
) -> Tuple[pd.DataFrame, Dict[str, List[str]]]:
    """
    DWPI_ACCESSION_NUMBER の配列に対して、DWPI_PUBLICATION_NUMBER を取得する。
    戻り値: (DataFrame, {accession -> [pub1, pub2, ...]})
    """
    accs = [str(a).strip() for a in accession_numbers if str(a).strip()]
    if not accs:
        return pd.DataFrame(columns=["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER"]), {}

    # 分割バッチ
    batches = _chunked(accs, max(1, batch_size))

    all_rows: List[dict] = []
    for batch in batches:
        try:
            js = _post_sql_in(
                api_key=api_key,
                field="DWPI_ACCESSION_NUMBER",
                values=batch,
                fields=["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER"],
                limit=10000,
                offset=0,
                timeout=timeout,
            )
        except requests.exceptions.RequestException as e:
            # 必要に応じてロギング/再試行（ここでは透過的に例外再送出）
            raise

        # rows抽出（キー差異に頑健）
        rows = []
        if isinstance(js, dict):
            for key in ("RESULTS", "results", "data", "records", "result"):
                if key in js and isinstance(js[key], list):
                    rows = js[key]
                    break
            if not rows:
                for k, v in js.items():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        rows = v
                        break
        elif isinstance(js, list):
            rows = js

        if rows:
            all_rows.extend(rows)

    if not all_rows:
        # 空データで返す
        empty_df = pd.DataFrame(columns=["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER"])
        return empty_df, {}

    fam_df = pd.DataFrame(all_rows)

    # 列名の大小無視で特定
    def _find_col(df: pd.DataFrame, upper: str) -> Optional[str]:
        for c in df.columns:
            if str(c).strip().upper() == upper:
                return c
        return None

    col_famid = _find_col(fam_df, "DWPI_ACCESSION_NUMBER")
    col_pub   = _find_col(fam_df, "DWPI_PUBLICATION_NUMBER")
    if col_famid is None or col_pub is None:
        # 想定列がない場合はそのまま返す
        fam_df = fam_df.copy()
        fam_df["DWPI_ACCESSION_NUMBER"] = fam_df.get(col_famid, pd.NA)
        fam_df["DWPI_PUBLICATION_NUMBER"] = fam_df.get(col_pub, pd.NA)
        return fam_df[["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER"]], {}

    fam_df = fam_df[[col_famid, col_pub]].rename(columns={
        col_famid: "DWPI_ACCESSION_NUMBER",
        col_pub: "DWPI_PUBLICATION_NUMBER",
    })
    fam_df["DWPI_ACCESSION_NUMBER"] = fam_df["DWPI_ACCESSION_NUMBER"].astype(str).str.strip()
    fam_df["DWPI_PUBLICATION_NUMBER"] = fam_df["DWPI_PUBLICATION_NUMBER"].map(_normalize_pub_id)

    # dict へ集計
    fam_map: Dict[str, List[str]] = (
        fam_df.dropna(subset=["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER"])
              .groupby("DWPI_ACCESSION_NUMBER")["DWPI_PUBLICATION_NUMBER"]
              .apply(lambda s: sorted({p for p in s if p}))
              .to_dict()
    )

    return fam_df, fam_map


if __name__ == "__main__":
    # 簡易CLI：環境変数 IP_DATA_API と 引数のACC配列でCSVを出力
    import argparse, sys, csv
    parser = argparse.ArgumentParser()
    parser.add_argument("--acc", nargs="+", required=True, help="DWPI accession numbers (e.g., 2013F51294 2008N95044)")
    parser.add_argument("--out", default="dwpi_family.csv")
    parser.add_argument("--batch", type=int, default=200)
    args = parser.parse_args()

    api_key = os.environ.get("IP_DATA_API", "").strip()
    if not api_key:
        print("ERROR: set IP_DATA_API in your environment.", file=sys.stderr)
        sys.exit(1)

    df, fam_map = search_dwpi_publications_by_accessions(
        api_key=api_key,
        accession_numbers=args.acc,
        batch_size=args.batch,
        timeout=DEFAULT_TIMEOUT,
    )
    df.to_csv(args.out, index=False, encoding="utf-8")
    print(f"Wrote CSV: {args.out} (rows={len(df)})")
