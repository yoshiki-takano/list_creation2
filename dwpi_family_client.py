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
    
# # dwpi_family_client.py 内（任意）
# def to_aggregated_csv(df: pd.DataFrame, out_path: str, sep: str = " | "):
#     # df は ["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER"] のロング形式
#     agg = (df.dropna()
#              .groupby("DWPI_ACCESSION_NUMBER")["DWPI_PUBLICATION_NUMBER"]
#              .apply(lambda s: sep.join(sorted({p for p in s if p})))
#              .reset_index())
#     agg.to_csv(out_path, index=False, encoding="utf-8")




# # dwpi_family_client.py
# # -*- coding: utf-8 -*-
# from __future__ import annotations

# import os
# import re
# import json
# from typing import Dict, Iterable, List, Optional, Set, Tuple

# import requests
# import pandas as pd

# API_URL = "https://api.clarivate.com/patents/search"
# DEFAULT_TIMEOUT = (10, 90)  # (connect, read)


# # -------------------------
# # 小ユーティリティ
# # -------------------------
# def _chunked(seq: Iterable[str], n: int) -> List[List[str]]:
#     lst = list(seq)
#     return [lst[i:i + n] for i in range(0, len(lst), n)]


# _PN_TAIL_DATE_RE = re.compile(r"^([A-Z]{2}[A-Z0-9]+[A-Z])(\d{8})$")  # 例: US20190123456A1 + 20190516


# def normalize_pub_id(v: object) -> Optional[str]:
#     """
#     PUBLICATION_NUMBER / DWPI_PUBLICATION_NUMBER の表記正規化:
#       - 前後空白除去
#       - 末尾 '_' を除去
#       - 稀に末尾に 8桁日付が連結されるケースをトリム（例: US...A120190516 → US...A1）
#     """
#     if v is None:
#         return None
#     s = str(v).strip()
#     if not s:
#         return None
#     # '_' のみの連なりを除去
#     s = s.rstrip("_")
#     # 末尾8桁日付を削除（直前が英字のとき＝KindCodeの直後に日付）
#     m = _PN_TAIL_DATE_RE.match(s)
#     if m:
#         s = m.group(1)
#     return s or None


# def _rows_from_js(js: object) -> List[dict]:
#     """
#     Clarivate API の典型キー（RESULTS/results/data/records/result）を安全に抽出。
#     """
#     if isinstance(js, dict):
#         for key in ("RESULTS", "results", "data", "records", "result"):
#             if key in js and isinstance(js[key], list):
#                 return js[key]
#         # フォールバック：dict配下の最初の list[dict]
#         for v in js.values():
#             if isinstance(v, list) and v and isinstance(v[0], dict):
#                 return v
#     elif isinstance(js, list):
#         return js
#     return []


# def _collect_field_any(value: object, target_key_upper: str) -> Set[str]:
#     """
#     ネストされた JSON から、指定キー（大文字無視）に該当する値（文字/数値/配列/辞書内）を再帰的に収集。
#     """
#     out: Set[str] = set()
#     if value is None:
#         return out

#     if isinstance(value, (str, int, float)):
#         s = normalize_pub_id(value)
#         if s:
#             out.add(s)
#         return out

#     if isinstance(value, list):
#         for e in value:
#             out |= _collect_field_any(e, target_key_upper)
#         return out

#     if isinstance(value, dict):
#         for k, v in value.items():
#             if str(k).strip().upper() == target_key_upper:
#                 out |= _collect_field_any(v, target_key_upper)
#             else:
#                 out |= _collect_field_any(v, target_key_upper)
#         return out

#     return out


# def _collect_dwpi_publications(record: dict) -> Set[str]:
#     """
#     レコード配下のどこに居ても、DWPI_PUBLICATION_NUMBER を集める。
#     """
#     return _collect_field_any(record, "DWPI_PUBLICATION_NUMBER")


# def _collect_publication_numbers(record: dict) -> Set[str]:
#     """
#     レコード配下のどこに居ても、PUBLICATION_NUMBER を集める。
#     """
#     return _collect_field_any(record, "PUBLICATION_NUMBER")


# # -------------------------
# # HTTP 実行（フォールバック付き）
# # -------------------------
# def _post_basic_publication_in(
#     api_key: str,
#     publications: List[str],
#     use_fields: bool = True,
#     timeout: Tuple[int, int] = DEFAULT_TIMEOUT,
# ) -> dict:
#     """
#     ALG=BASIC × PUBLICATION_NUMBER IN (...) で POST。
#     use_fields=True で FIELDS を明示、False で FIELDS 無し（サーバエラー回避用フォールバック）。
#     """
#     headers = {
#         "X-ApiKey": api_key,
#         "Content-Type": "application/json",
#         "accept": "application/json",
#     }

#     query_block = [{
#         "ALG": "BASIC",
#         "FIELD": "PUBLICATION_NUMBER",
#         "OP": "IN",
#         "VALUE": publications,
#     }]
#     payload = {
#         "QUERY": query_block,
#         "LIMIT": 10000,
#         "OFFSET": 0,
#     }
#     if use_fields:
#         # seed PN を行に帰属させるために、PUBLICATION_NUMBER をなるべく返してほしい
#         payload["FIELDS"] = ["PUBLICATION_NUMBER", "DWPI_PUBLICATION_NUMBER"]

#     r = requests.post(API_URL, headers=headers, json=payload, timeout=timeout)
#     r.raise_for_status()
#     return r.json()


# # -------------------------
# # 公報番号 -> DWPIファミリPN 集約
# # -------------------------
# def search_dwpi_publications_by_publications(
#     api_key: str,
#     publication_numbers: List[str],
#     batch_size: int = 200,
#     timeout: Tuple[int, int] = DEFAULT_TIMEOUT,
# ) -> Tuple[pd.DataFrame, Dict[str, List[str]]]:
#     """
#     入力: 公報番号のリスト
#     出力: (ロング形式DF, {seed_publication -> [DWPI_PUBLICATION_NUMBER, ...]})

#     - バッチごとに: FIELDSあり → ダメなら FIELDSなし へフォールバック
#     - 返却JSONは総当たりで DWPI_PUBLICATION_NUMBER / PUBLICATION_NUMBER を抽出
#     - seedごとのファミリPNリストを構築。自身のPNを含んでしまう場合は、上位で除外可能。
#     """
#     seeds = [normalize_pub_id(p) for p in publication_numbers]
#     seeds = [p for p in seeds if p]
#     if not seeds:
#         empty_df = pd.DataFrame(columns=["SEED_PUBLICATION_NUMBER", "DWPI_PUBLICATION_NUMBER"])
#         return empty_df, {}

#     batches = _chunked(seeds, max(1, batch_size))
#     mapping: Dict[str, Set[str]] = {p: set() for p in seeds}
#     rows_all: List[Tuple[str, str]] = []  # (seed, fam_pn)

#     for batch in batches:
#         # 1) FIELDSあり
#         try:
#             js = _post_basic_publication_in(api_key, batch, use_fields=True, timeout=timeout)
#         except requests.exceptions.RequestException:
#             js = None

#         # 2) FIELDSなしにフォールバック
#         if not isinstance(js, (dict, list)):
#             try:
#                 js = _post_basic_publication_in(api_key, batch, use_fields=False, timeout=timeout)
#             except requests.exceptions.RequestException as e2:
#                 # このバッチの seed すべてを "未取得" として扱う（後段で注記）
#                 for seed in batch:
#                     mapping.setdefault(seed, set())
#                 continue

#         rows = _rows_from_js(js)
#         if not rows:
#             # 0件。バッチ全体を未取得扱い（後段の注記で追える）
#             for seed in batch:
#                 mapping.setdefault(seed, set())
#             continue

#         # 各レコードから seed PN を推定（PUBLICATION_NUMBER の集合とバッチの積集合）
#         for rec in rows:
#             rec_pns = _collect_publication_numbers(rec)
#             seed_hits = sorted({p for p in rec_pns if p in batch})
#             fam_pns = _collect_dwpi_publications(rec)
#             if not fam_pns:
#                 continue
#             if seed_hits:
#                 for seed in seed_hits:
#                     for fam in fam_pns:
#                         mapping.setdefault(seed, set()).add(fam)
#                         rows_all.append((seed, fam))
#             else:
#                 # seedが見つからない場合：バッチの seed 全員に配布は危険なのでスキップ
#                 # もし“多くのケースで seed が返ってこない”環境なら、FIELDSあり成功時に PUBLICATION_NUMBER が入るので、
#                 # そちらのルートを優先できるように上の順序にしている。
#                 continue

#     # ロング形式DF
#     df_long = pd.DataFrame(rows_all, columns=["SEED_PUBLICATION_NUMBER", "DWPI_PUBLICATION_NUMBER"]).drop_duplicates()
#     # dict: seed -> sorted list
#     fam_map: Dict[str, List[str]] = {k: sorted({normalize_pub_id(v) for v in vs if normalize_pub_id(v)})
#                                      for k, vs in mapping.items()}

#     return df_long, fam_map


# if __name__ == "__main__":
#     # 簡易CLI: 環境変数 IP_DATA_API / 引数 seedPN群 / 出力CSV
#     import argparse, sys
#     parser = argparse.ArgumentParser()
#     parser.add_argument("--pn", nargs="+", required=True, help="Seed publication numbers (PUBLICATION_NUMBER)")
#     parser.add_argument("--out", default="dwpi_family_from_pn.csv")
#     parser.add_argument("--batch", type=int, default=200)
#     args = parser.parse_args()

#     API_KEY = os.environ.get("IP_DATA_API", "").strip()
#     if not API_KEY:
#         print("ERROR: set IP_DATA_API", file=sys.stderr)
#         sys.exit(1)

#     df, fam_map = search_dwpi_publications_by_publications(
#         api_key=API_KEY, publication_numbers=args.pn, batch_size=args.batch, timeout=DEFAULT_TIMEOUT
#     )
#     df.to_csv(args.out, index=False, encoding="utf-8")
#     print(f"Wrote: {args.out} rows={len(df)} seeds={len(fam_map)}")

