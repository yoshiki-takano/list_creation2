# -*- coding: utf-8 -*-
"""JP-NET CSV の日本語書誌情報で、出力行の JP/WO 公報の値を置換する。"""

import io
import re
import unicodedata

import pandas as pd

LIST_SEP = " | "
PRIORITY = {
    "権利者優先": ["権利者（審）", "出願人（審）", "出願人"],
    "出願人優先": ["出願人", "出願人（審）", "権利者（審）"],
}
# key: (output column, CSV headers in priority order (None = applicant priority), comma-separated list)
FIELDS = {
    "title": ("タイトル", ["発明（考案）名称"], False),
    "applicant": ("出願人/権利者", None, True),
    "inventor": ("発明者", ["発明（考案）者"], True),
    "abstract": ("抄録", ["要約"], False),
    "indep_claims": ("独立請求項", ["独立請求項"], False),
    "claims": ("全請求項", ["請求の範囲"], False),
    "claim1": ("請求項1", ["独立請求項", "請求の範囲"], False),
    "status": ("ステータス", ["ステータス情報"], False),
}
STATUS_MAP = {"Z01": "有効", "Z03": "有効", "Z02": "失効", "Z04": "失効"}
STATUS_RE = re.compile(r"Z0[1-4]")
CLAIM_MARK_RE = re.compile(r"【請求項[０-９0-9]+】")
PUBNO_RE = re.compile(r"^(JP|WO)(\d+)([A-Z]\d?)?$")


def nfkc(s) -> str:
    return unicodedata.normalize("NFKC", str(s)).strip()


def _col_key(name) -> str:
    return re.sub(r"\s+", "", nfkc(name))


def find_col(columns, name):
    # JP-NET headers may contain stray spaces, e.g. "出願人 （審）"
    target = _col_key(name)
    return next((c for c in columns if _col_key(c) == target), None)


def read_csv(data: bytes) -> pd.DataFrame:
    for enc in ("cp932", "utf-8-sig"):
        try:
            return pd.read_csv(io.BytesIO(data), encoding=enc, dtype=str, keep_default_na=False)
        except UnicodeDecodeError:
            continue
    raise ValueError("CSVの文字コードを判別できません（cp932 / UTF-8 に対応）")


def parse_pubno(value):
    if value is None:
        return None
    s = re.sub(r"[\s\-/]", "", nfkc(value)).upper()
    m = PUBNO_RE.match(s)
    if not m:
        return None
    country, digits, kind = m.group(1), m.group(2), m.group(3) or ""
    if country == "WO":
        return "wo", "WO" + digits
    if kind.startswith("B"):
        # 10 digits = 4-digit-year examined publication (公告); otherwise registration number
        if len(digits) == 10:
            return "kokoku", digits
        return "reg", str(int(digits))
    if len(digits) in (7, 8):
        # Pre-2000 era format: yy + 6-digit serial (Heisei yy<=12, Showa otherwise)
        yy = int(digits[:-6])
        digits = f"{(1988 if yy <= 12 else 1925) + yy}{digits[-6:]}"
    return "pub", digits


# Rules ported from number-converter (di_to_jpnet_pub)
JPNET_KIND_MAP = {"B*": "B", "U*": "U", "B2": "B9", "B1": "B9"}
JP_DI_RE = re.compile(r"^JP([A-Z0-9]+?)([A-Z](?:[0-9]|\*)?)$")


def to_jpnet_number(value):
    """DI公報番号を JP-NET 番号形式に変換する。JP/WO 以外は None。"""
    if value is None:
        return None
    s = re.sub(r"[\s\-/]", "", nfkc(value)).upper()
    if s.startswith("WO"):
        return s if len(s) > 2 else None
    m = JP_DI_RE.match(s)
    if not m:
        return None
    num, kind = m.group(1), m.group(2)
    kind = JPNET_KIND_MAP.get(kind, kind)
    if kind == "A" and re.fullmatch(r"\d{7,8}", num) and int(num[:-6]) > 0:
        # Pre-2000 format: yy + 6-digit serial (Heisei yy<=12, Showa otherwise); serial 5xxxxx = 公表
        yy, serial = int(num[:-6]), num[-6:]
        if serial[0] == "5":
            kind = "T"
        return f"{kind:<2} {'H' if yy <= 12 else 'S'}{yy:02d}-{serial}"
    if kind == "A" and re.fullmatch(r"\d{10}", num) and num[4] == "5":
        kind = "T"
    if num.startswith("0"):
        num = num.lstrip("0") or "0"
    if re.fullmatch(r"\d{10}", num):
        num = f"{num[:4]}-{num[4:]}"
    return f"{kind:<2} {num}"


def build_jpnet_number_text(rows: list[dict], convert: bool = True) -> tuple[bytes, int]:
    """出力行の JP/WO 公報番号を1行1番号テキストにする。convert=False なら DPS 形式のまま。"""
    numbers = []
    for row in rows:
        for pub in str(row.get("公報番号", "")).split("|"):
            n = to_jpnet_number(pub)
            if n:
                numbers.append(n if convert else pub.strip())
    numbers = list(dict.fromkeys(numbers))
    text = "\n".join(numbers) + ("\n" if numbers else "")
    return text.encode("utf-8-sig"), len(numbers)


def first_claim(text: str) -> str:
    marks = list(CLAIM_MARK_RE.finditer(text))
    if not marks:
        return text.strip()
    end = marks[1].start() if len(marks) > 1 else len(text)
    body = text[marks[0].end():end].strip(" \u3000\r\n\t")
    return f"{marks[0].group(0)}{body}"


def to_status(code: str) -> str:
    if not code:
        return "有効"
    m = STATUS_RE.search(nfkc(code).upper())
    return STATUS_MAP[m.group(0)] if m else ""


def doc_key(kind: str, number: str):
    """JP-NET の公報種別＋公報番号を parse_pubno と同じキーに変換する。"""
    kind, number = nfkc(kind).upper(), nfkc(number).upper()
    if number.startswith("WO"):
        return "wo", number
    if not number.isdigit():
        return None
    if kind.startswith(("B", "Y")):
        if len(number) == 10:
            return "kokoku", number
        return "reg", str(int(number))
    return "pub", number


def build_index(df: pd.DataFrame, applicant_order):
    cols = df.columns
    kind_col = find_col(cols, "公報種別")
    doc_col = find_col(cols, "公報番号")
    if not (kind_col and doc_col):
        raise ValueError("CSVに番号照合用の列（公報種別・公報番号）がありません")
    wo_col = find_col(cols, "国際公開番号")
    src_cols = {}
    for key, (_, csv_names, _) in FIELDS.items():
        found = [c for c in (find_col(cols, n) for n in (csv_names or applicant_order)) if c]
        if found:
            src_cols[key] = found
    if not src_cols:
        raise ValueError("CSVに置換元の列（発明（考案）名称 など）がありません")

    index = {"wo": {}, "pub": {}, "reg": {}, "kokoku": {}}
    wo_fallback = {}

    def put(kind, key, rec):
        cur = index[kind].get(key)
        if cur is None:
            index[kind][key] = rec
        else:
            # Fill gaps from later duplicate rows of the same document
            for k, v in rec.items():
                if not cur.get(k) and v:
                    cur[k] = v

    for row in df.to_dict("records"):
        rec = {}
        for key, found in src_cols.items():
            value = next((row[c].strip() for c in found if row[c].strip()), "")
            if value and FIELDS[key][2]:
                value = LIST_SEP.join(a.strip() for a in value.split(",") if a.strip())
            if value and key == "claim1":
                value = first_claim(value)
            if key == "status":
                value = to_status(value)
            rec[key] = value

        key = doc_key(row[kind_col], row[doc_col])
        if key:
            put(*key, dict(rec))
        # 公表(T) rows carry the WO number; used only when no S/SP row exists for it
        wo = nfkc(row[wo_col]).upper() if wo_col else ""
        if wo.startswith("WO") and wo not in wo_fallback:
            wo_fallback[wo] = dict(rec)

    for wo, rec in wo_fallback.items():
        index["wo"].setdefault(wo, rec)

    return index, set(src_cols)


def substitute_rows(rows: list[dict], index, csv_fields, target_fields) -> dict:
    """target_fields（出力列名）のうち CSV に列がある項目を置換する。元の rows は変更しない。"""
    keys = [k for k, (col, _, _) in FIELDS.items() if k in csv_fields and col in target_fields]
    new_rows, changes, unmatched, target = [], [], [], 0
    for row in rows:
        row = dict(row)
        new_rows.append(row)
        pub = row.get("公報番号", "")
        parsed = parse_pubno(pub)
        if parsed is None:
            continue
        target += 1
        rec = index[parsed[0]].get(parsed[1])
        if rec is None:
            unmatched.append({"公報番号": pub})
            continue
        change = {"公報番号": pub}
        for key in keys:
            col = FIELDS[key][0]
            old, new = row.get(col, ""), rec.get(key)
            if new:
                row[col] = new
            change[f"{col}（前）"] = old
            change[f"{col}（後）"] = new or old
        changes.append(change)

    return {
        "rows": new_rows,
        "target": target,
        "changes": changes,
        "unmatched": unmatched,
        "replaced": [FIELDS[k][0] for k in keys],
        "skipped": [FIELDS[k][0] for k in FIELDS if FIELDS[k][0] in target_fields and k not in keys],
    }
