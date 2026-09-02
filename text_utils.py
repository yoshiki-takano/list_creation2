# -*- coding: utf-8 -*-
"""公報番号・タイトル・値の正規化を行う純粋関数群。"""

import re
from collections import OrderedDict

import pandas as pd

from constants import PUBNUM_RE


def norm_col_name(name: str) -> str:
    s = str(name).strip().upper()
    return re.sub(r"[\s_]+", "", s)


def to_text_keep_zero(value) -> str:
    """None は空文字にし、0 は "0" として保持する。"""
    if value is None:
        return ""
    return str(value).strip()


def is_nonempty_text(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set)):
        return any(is_nonempty_text(v) for v in value)
    return bool(str(value).strip())


def normalize_pubnum_key(text: str) -> str:
    s = str(text or "").strip().upper()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


def split_pipe_values(text: str) -> list[str]:
    return [x.strip() for x in str(text or "").split("|") if x.strip()]


def is_kr_registered(pub: str) -> bool:
    """KR 登録公報（末尾が B + 数字）かを判定する。"""
    return bool(pub) and pub.startswith("KR") and bool(re.search(r"B\d+$", pub))


def guid_last8_to_date(guid: str) -> str:
    """GUID から末尾8桁を取り出して YYYY-MM-DD へ変換する。失敗時は空文字。"""
    digits = re.sub(r"[^0-9]", "", guid)
    if len(digits) < 8:
        return ""
    tail = digits[-8:]
    try:
        y, m, dv = int(tail[:4]), int(tail[4:6]), int(tail[6:8])
        if 1900 <= y <= 2100 and 1 <= m <= 12 and 1 <= dv <= 31:
            return f"{y:04d}-{m:02d}-{dv:02d}"
    except ValueError:
        pass
    return ""


def titles_to_text_list(value) -> list[str]:
    out: list[str] = []
    if value is None:
        return out
    if isinstance(value, str):
        s = value.strip()
        return [s] if s else []
    if isinstance(value, (list, tuple, set)):
        for x in value:
            out.extend(titles_to_text_list(x))
        return out
    if isinstance(value, dict):
        for v in value.values():
            out.extend(titles_to_text_list(v))
        return out
    s = str(value).strip()
    return [s] if s else []


def pick_title_lang(node, lang_preferred: str = "en") -> list[str]:
    if node is None:
        return []
    if isinstance(node, dict):
        if lang_preferred in node:
            vals = titles_to_text_list(node.get(lang_preferred))
            if vals:
                return vals
        out: list[str] = []
        for v in node.values():
            out.extend(titles_to_text_list(v))
        return out
    return titles_to_text_list(node)


def format_title_by_priority(titles_value, title_first_value) -> str:
    """採用順: TITLES.TEXT > orig.en > mat.en > docdb.en > native.en"""
    candidates: list[str] = []
    candidates.extend(titles_to_text_list(title_first_value))

    if isinstance(titles_value, dict):
        for key in ("orig", "mat", "docdb", "native"):
            if key in titles_value:
                candidates.extend(pick_title_lang(titles_value.get(key), lang_preferred="en"))
    else:
        candidates.extend(titles_to_text_list(titles_value))

    uniq = list(OrderedDict.fromkeys([c for c in candidates if c]))
    return uniq[0] if uniq else ""


def extract_dwpi_assignee_codes(value) -> list[str]:
    """DWPI_ASSIGNEES から CODE を順序保持で抽出する。"""
    codes: list[str] = []

    def _walk(node) -> None:
        if node is None:
            return
        if isinstance(node, dict):
            if "CODE" in node:
                c = str(node.get("CODE", "")).strip()
                if c:
                    codes.append(c)
            for v in node.values():
                _walk(v)
            return
        if isinstance(node, (list, tuple, set)):
            for x in node:
                _walk(x)
            return

    _walk(value)
    return list(OrderedDict.fromkeys(codes))


def extract_publication_numbers(series: pd.Series) -> tuple[list[str], list[str]]:
    """
    入力列から公報番号を抽出して正規化する。
    - セル内に複数値がある場合（, ; | 改行）は分割
    - 前後空白・引用符を除去
    - 英数字以外を取り除いた結果で形式チェック
    戻り値: (valid_pub_numbers, invalid_samples)
    """
    valid: list[str] = []
    invalid: list[str] = []

    for raw_cell in series.dropna().astype(str):
        # xlsm で1セルに複数番号が入るケースを分解
        parts = re.split(r"[\n\r\t,;|]+", raw_cell)
        for p in parts:
            s0 = p.strip().strip('"').strip("'")
            if not s0:
                continue
            s = s0.upper()
            # 全角空白などを除去
            s = re.sub(r"\s+", "", s)
            # 余計な記号を除去（例: JP2005135453A. / [JP2005...]）
            s = re.sub(r"[^A-Z0-9]", "", s)

            if s and PUBNUM_RE.fullmatch(s):
                valid.append(s)
            else:
                invalid.append(s0)

    # 順序保持で重複除去
    valid = list(OrderedDict.fromkeys(valid))
    invalid = list(OrderedDict.fromkeys(invalid))
    return valid, invalid
