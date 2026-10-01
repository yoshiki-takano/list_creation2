import os
import json
import sys
import csv
import re
import requests
from collections import OrderedDict
from datetime import datetime
import pathlib  # 任意：保存先パスを安全に扱いたい場合
import time
import html  # ← 追加：タグのアンエスケープで使用
import xml.etree.ElementTree as ET  # ★ 追加：XMLパース
from xml.sax.saxutils import escape as xml_escape

VERBOSE = True  # 途中経過を出したい時は True

_t0 = time.perf_counter()
def _elapsed():
    return f"{time.perf_counter() - _t0:6.1f}s"

def printp(msg: str):
    if VERBOSE:
        print(f"[{_elapsed()}] {msg}")
        sys.stdout.flush()

# =========================================
# XML 名前空間（Clarivate tsip/tsxm）★追加
# =========================================
NS = {
    "tsip": "http://schemas.thomson.com/ts/20041221/tsip",
    "tsxm": "http://schemas.thomson.com/ts/20041221/tsxm",
}

# ===== Debug utilities =====
def _preview_text(s: str, limit: int = 160) -> str:
    if s is None:
        return ""
    t = str(s).replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
    return t if len(t) <= limit else t[:limit] + " ..."

def debug_shape(x, label: str = "", max_keys: int = 20, max_preview: int = 160):
    return  # ミュート中 (有効にするには この行を削除)
    try:
        hdr = f"[shape] {label}: type={type(x)}"
        printp(hdr)
        if isinstance(x, list):
            printp(f"[shape] {label}: list length={len(x)}")
            if x:
                x0 = x[0]
                printp(f"[shape] {label}: element[0] type={type(x0)}")
                if isinstance(x0, dict):
                    k0 = list(x0.keys())[:max_keys]
                    printp(f"[shape] {label}: element[0] keys={k0}")
                    sample = x0.get("XML") or x0.get("TEXT") or x0.get("CLAIM") or x0.get("CLAIM_TEXT")
                    if sample:
                        printp(f"[shape] {label}: element[0] body(Preview)={_preview_text(sample, max_preview)}")
        elif isinstance(x, dict):
            keys = list(x.keys())[:max_keys]
            printp(f"[shape] {label}: dict keys={keys}")
            for probe in ("mat", "pct", "orig", "en", "XML", "TEXT", "CLAIM", "CLAIM_TEXT", "LANGUAGE", "INDEX"):
                if probe in x:
                    val = x[probe]
                    if isinstance(val, (str, int, float)):
                        printp(f"[shape] {label}: {probe} -> {type(val)} preview={_preview_text(val, max_preview)}")
                    elif isinstance(val, dict):
                        printp(f"[shape] {label}: {probe} -> dict keys={list(val.keys())[:max_keys]}")
                    elif isinstance(val, list):
                        printp(f"[shape] {label}: {probe} -> list length={len(val)}; head={type(val[0]) if val else None}")
        else:
            if isinstance(x, str):
                printp(f"[shape] {label}: str preview={_preview_text(x, max_preview)}")
            else:
                printp(f"[shape] {label}: value preview={_preview_text(x, max_preview)}")
    except Exception as e:
        printp(f"[shape] {label}: debug_shape error: {e}")



# ─────────────────────────────────────────────────────────────────────────────
# クリーニング系ユーティリティ（既にあればそのまま/なければ以下を採用）
# ─────────────────────────────────────────────────────────────────────────────
def _cleanup_body(s: str) -> str:
    """HTML実体参照のデコード（二重エスケープ対応）+ ホワイトスペース正規化。"""
    if s is None:
        return ""
    t = str(s)
    # 壊れた数値文字参照の補修（"& #10;" → "&#10;" 等）
    t = re.sub(r"&\s+#", "&#", t)
    # HTML 実体参照のデコード（&amp; → &, &lt; → <, &gt; → >, &#10; → LF 等）
    t = html.unescape(t)
    # 二重エスケープ対応: &amp;#13; → &#13; → CR
    t = re.sub(r"&\s+#", "&#", t)
    t = html.unescape(t)
    # 改行→空白、余分な空白の縮約
    t = re.sub(r"\s*[\r\n]+\s*", " ", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip()

# def _cleanup_body(raw: str) -> str:
# # -     t = re.sub(r"\s*\n\s*", " ", raw)
#     t = str(raw)
#     # 1) ★ 数字の途中改行を先に連結（例: "1 \r\n 0." → "10." / "1 \n 23." → "123."）
#     #    数字の直後に改行があり、直後も数字で始まるときだけを対象にするので副作用は限定的
#     # t = re.sub(r'(?<=\d)\s*\r?\n\s*(?=\d)', '', t)
#     t = re.sub(r'(?<=\d)\s*(?:\r?\n|\\r?\\n)\s*(?=\d)', '', t)
#     # 2) 残りの改行はスペースに畳む（既存動作と同じ）
#     t = re.sub(r"\s*\n\s*", " ", t)
#     t = re.sub(r"\s{2,}", " ", t).strip()
#     t = re.sub(r"\((\[A-Z\]{1,3})\s+(\d+)\.", r"(\1\2.", t)
#     t = re.sub(r"\((CA-)\s+(\d+)\.", r"(\1\2.", t, flags=re.IGNORECASE)
#     t = re.sub(r"([\-A-Za-z])\s+(\d+)\.", r"\1\2.", t)
#     return t

# ─────────────────────────────────────────────────────────────────────────────
# タグ専用アンエスケープ（&amp; は展開しない：XMLテキストを壊さない）
# ─────────────────────────────────────────────────────────────────────────────
def _safe_unescape_tags(s: str) -> str:
    """
    &lt; と &gt; だけを実体参照から復元し、&amp; はそのまま残す。
    """
    if s is None:
        return ""
    t = str(s)
    # 先に制御文字（XML NG）を潰す：\x00-\x08,\x0B,\x0C,\x0E-\x1F
    t = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", " ", t)
    # タグ括弧のみ復元
    t = t.replace("&lt;", "<").replace("&gt;", ">")
    return t

# ─────────────────────────────────────────────────────────────────────────────
# 番号の正規化・重複ヘッダ除去・XMLパース補助
# ─────────────────────────────────────────────────────────────────────────────
def _norm_number(num: str) -> str:
    """
    '0001' -> '1'、'CLM-00015' -> '15'
    """
    if not num:
        return ""
    s = str(num).strip()
    # 範囲（例: "17-18"）は呼び出し側で展開するため保持する
    rng = re.fullmatch(r"(\d+)\s*-\s*(\d+)", s)
    if rng:
        return f"{int(rng.group(1))}-{int(rng.group(2))}"
    # id 等から末尾の数字列を抽出
    m = re.search(r"(\d+)$", s)
    if m:
        s = m.group(1)
    # 先頭ゼロ除去（ゼロのみは '0'）
    s = re.sub(r"^0+(?=\d)", "", s) or "0"
    return s

def _rm_duplicate_leading_number(text: str, num: str) -> str:
    """
    本文先頭に重複する見出し（<b>num</b>. / num. / num) / num, / 全角 ． など）を剥がす。
    先頭のみを対象。本文中の数値は触らない。
    """
    if not text:
        return ""
    t = text.lstrip()
    pat = rf"^(?:<b>\s*)?0*{re.escape(num)}(?:\s*</b>)?\s*[\.,，,．\)]\s*"
    return re.sub(pat, "", t, count=1, flags=re.IGNORECASE)

def _parse_fragment_as_root(xml_or_fragment: str) -> ET.Element:
    """
    XML 断片を <root> に包んでパースする。
    1) まず生のままパースを試みる（&lt; 等のエンティティを正しく保持）
    2) 失敗したら &lt;/&gt; をアンエスケープして再試行（二重エンコード対応）
    3) それでも失敗したらタグを剥がしてテキスト化
    """
    raw = xml_or_fragment or ""
    # XML NG の制御文字を除去
    raw = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", " ", raw)
    ns_decl = (
        f"xmlns:tsip='{NS['tsip']}' xmlns:tsxm='{NS['tsxm']}' "
        f"xmlns='{NS['tsxm']}'"
    )
    # Try 1: 生のままパース（正規 XML — &lt; は XML パーサがテキストに復元）
    try:
        return ET.fromstring(f"<root {ns_decl}>{raw}</root>")
    except ET.ParseError:
        pass
    # Try 2: &lt;/&gt; をアンエスケープ（二重エスケープされた XML 用）
    frag = raw.replace("&lt;", "<").replace("&gt;", ">")
    try:
        return ET.fromstring(f"<root {ns_decl}>{frag}</root>")
    except ET.ParseError:
        # Last resort: タグを削除してテキスト化
        text_only = re.sub(r"<[^>]+>", " ", frag)
        text_only = _cleanup_body(text_only)
        safe = xml_escape(text_only)
        return ET.fromstring(f"<root>{safe}</root>")

    # """
    # エスケープ解除済みの XML 断片を <root> に包んで ElementTree に渡す。
    # tsip/tsxm の NS を必ず宣言（CLAIMS サンプルの実データを考慮）。
    # """
    # frag = xml_or_fragment if xml_or_fragment is not None else ""
    # wrapped = (
    #     f"<root xmlns:tsip='{NS['tsip']}' xmlns:tsxm='{NS['tsxm']}' "
    #     f"xmlns='{NS['tsxm']}'>"
    #     f"{frag}</root>"
    # )
    # try:
    #     return ET.fromstring(wrapped)
    # except ET.ParseError:
    #     # どうしてもパースできない場合はタグを剥がして返す（最後の保険）
    #     return ET.fromstring(f"<root>{re.sub(r'<[^>]+>', '', frag)}</root>")

# ★ 標準 xml.etree.ElementTree の findall は XPath の | (和集合) をサポートしないため、
#   個別に findall を呼び出して結合するヘルパー。
_CLAIM_XPATHS = (".//tsip:claimTsxm", ".//tsxm:claim-text", ".//tsxm:claim", ".//tsxm:clm")

def _findall_claim_elements(root: ET.Element) -> list[ET.Element]:
    """複数の XPath を個別に検索し、重複排除して返す。"""
    seen_ids: set[int] = set()
    out: list[ET.Element] = []
    for xp in _CLAIM_XPATHS:
        for el in root.findall(xp, NS):
            eid = id(el)
            if eid not in seen_ids:
                seen_ids.add(eid)
                out.append(el)
    return out

def _find_first_claim_element(root: ET.Element) -> ET.Element | None:
    """
    最初に見つかった請求項要素を返す。順序は tsip:claimTsxm → tsxm:claim-text → tsxm:claim → tsxm:clm
    """
    for xp in _CLAIM_XPATHS:
        el = root.find(xp, NS)
        if el is not None:
            return el
    return None


# ========== 設定 ==========
API_URL = "https://api.clarivate.com/patents/search"  # 末尾スラッシュなし推奨
API_KEY_ENV = "IP_DATA_API"  # あなたの環境変数名
TIMEOUT = (10, 60)
BATCH_SIZE = 80  # IN の1バッチ件数（契約・挙動に合わせて調整可）
DOC_API_URL = "https://api.clarivate.com/patents/document/json/"
DOC_BATCH_SIZE = 40  # ← 追加：GUID の1バッチ件数（応答サイズを考慮して控えめ）


FIELDS_REQ_LIGHT = [
    "DWPI_ACCESSION_NUMBER", "PUBLICATION_NUMBER", "PUBLICATION_DATE",
    "DEAD_ALIVE_STATUS", "APPLICATION_NUMBER", "APPLICATION_DATE",
    "GRANT_DATE", "DSI_STRENGTH_INDEX", "DWPI_TITLE", "GUID",
]
FIELDS_REQ_HEAVY = [
    "PUBLICATION_NUMBER", # 結合のためのキー
    "CPC_CURRENT", "JP_CLASS_FI_CODE", 
    "ASSIGNEE_NAME", "DWPI_ASSIGNEE_CODE",
    "INVENTOR_NAME", 
]


# 出力の列（列名/順番）
# ★ 要望に基づき先頭に「国コード」、末尾に「特許分類」を追加。
# ★ CPC_CURRENT / JP_CLASS_FI_CODE は「表示しない」ため含めない。
OUTPUT_FIELDS = [
    "国コード", "ファミリー番号", "公報番号", "公開日", "ステータス", 
    "出願人/権利者", "出願人コード", "タイトル", "発明者", 
    "DWPIタイトル", "公開番号", "登録番号", "登録日",
    "出願日", "出願番号", "優先権情報", "特許分類", 
    "DWPIファミリ", 
    "五庁有効ファミリ", "五庁失効ファミリ", "その他ファミリ",
    "DSI index",
    # "最初の請求項（英語）", "独立請求項（英語）", "全請求項（英語）",
    'DWPI抄録（新規性）', 'DWPI抄録（優位性）', 'DWPI抄録（用途）',
]

# # ※ クレーム3列も CSV に出したい場合は、下のコメントアウトを有効化してください
# OUTPUT_FIELDS += ["最初の請求項", "独立請求項", "全請求項"]
# OUTPUT_FIELDS += ['DWPI抄録（新規性）', 'DWPI抄録（優位性）', 'DWPI抄録（用途）']


# ========== 正規化ユーティリティ ==========
def _split_candidates(s: str) -> list[str]:
    """区切りが '|' だけでなく改行や複数スペースの可能性も考慮して分割し、空要素除去。"""
    if not s:
        return []
    s = s.replace("\\\n", " ").replace("\\\r\n", " ")
    s = s.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = re.sub(r"\s{2,}", " ", s).strip()
    parts = [p.strip() for p in (s.split("|") if "|" in s else s.split(" ")) if p.strip()]
    return parts

def normalize_cpc_cell(value) -> str:
    """CPC を ' | ' 結合、重複除去（順序維持）。"""
    items: list[str] = []
    if isinstance(value, (list, tuple, set)):
        items = [str(v).strip() for v in value if str(v).strip()]
    elif isinstance(value, str):
        items = _split_candidates(value)
    elif value is None:
        items = []
    else:
        items = [str(value).strip()]
    seen = OrderedDict()
    for x in items:
        if x and x not in seen:
            seen[x] = True
    return " | ".join(seen.keys())


def normalize_fi_cell(value) -> str:
    """
    FI を整形。
    - 行継続/改行/タブ/バックスラッシュを除去
    - 余分なスペース圧縮
    - 区切りは ' | ' に正規化
    - 重複除去（順序保持）
    """
    if value is None:
        return ""

    # 1) まず文字列へ（配列は一旦 ' | ' で仮結合）
    if isinstance(value, (list, tuple, set)):
        s = " | ".join(map(str, value))
    else:
        s = str(value)

    # 2) バックスラッシュ(\) と改行・タブを一掃
    #    （行継続記号やエスケープの痕跡を完全除去）
    s = s.replace("\\", " ")
    s = s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")

    # 3) 複数スペースを1個へ
    s = re.sub(r"\s{2,}", " ", s).strip()

    # 4) '|' があればそれで、無ければ空白で分割
    parts = s.split("|") if "|" in s else s.split(" ")

    cleaned = []
    for p in parts:
        p = re.sub(r"\s{2,}", " ", p).strip(" |")

        if not p:
            continue

        # 5) コード断片内部の“不要な空白”をできる範囲で除去
        #    例: "G06F001200 550K" -> "G06F001200550K"
        p = re.sub(r"(?<=\w)\s+(?=\w)", "", p)

        # 6) 再度前後の空白除去
        p = p.strip()
        if p:
            cleaned.append(p)

    # 7) 重複除去（順序保持）
    seen = OrderedDict()
    for x in cleaned:
        if x and x not in seen:
            seen[x] = True

    return " | ".join(seen.keys())

def normalize_cell(field_name: str, value):
    """出力セルの整形（CPC/FI は専用、それ以外は配列なら ' | '、None は空）。"""
    if field_name == "CPC_CURRENT":
        return normalize_cpc_cell(value)
    if field_name == "JP_CLASS_FI_CODE":
        return normalize_fi_cell(value)
    if isinstance(value, (list, tuple, set)):
        vals = [str(v).strip() for v in value if str(v).strip()]
        return " | ".join(vals)
    return "" if value is None else str(value)

def map_status(code: str) -> str:
    """
    DEAD_ALIVE_STATUS のコードを日本語にマッピング。
    - 'A'/'I' → '有効'
    - 'D' → '失効'
    - その他/空 → 空文字
    """
    if not code:
        return ""
    c = str(code).strip().upper()
    if c in ("A", "I", "N", ""):
        return "有効"
    if c == "D":
        return "失効"
    return ""

def _clean_assignee_name(s: str) -> str:
    """
    出願人/権利者名の末尾ピリオドを削除し、前後空白をトリム。
    例: 'ABC Corp.' → 'ABC Corp'
    """
    if s is None:
        return ""
    # 前後空白を除去 → 末尾の '.' を1つ以上除去 → さらに前後空白を再トリム
    return re.sub(r'\.+$', '', str(s).strip()).strip()

def _split_assignee_items(s: str) -> list[str]:
    """
    アサイニー名の分割：
    - 改行/タブはスペース化、複数スペースは1つへ
    - '|' があればそれで分割
    - なければ 1 件として扱う（←空白では分割しない）
    """
    if s is None:
        return []
    s = str(s)
    s = s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    s = re.sub(r"\s{2,}", " ", s).strip()
    if "|" in s:
        return [p.strip() for p in s.split("|") if p.strip()]
    return [s]  # 空白は分割しない

def normalize_assignee_cell(value) -> str:
    """
    ASSIGNEE_NAME を正規化：
    - 末尾 '.' 削除
    - 重複除去（順序保持）
    - ' | ' 連結
    - 入力が list/tuple/set/str/その他 いずれでも可
    """
    items: list[str] = []
    if value is None:
        items = []
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            items.extend(_split_assignee_items(v))
    elif isinstance(value, str):
        items = _split_assignee_items(value)
    else:
        items = [str(value).strip()]

    cleaned = [_clean_assignee_name(x) for x in items if str(x).strip()]
    seen = OrderedDict()
    for x in cleaned:
        if x and x not in seen:
            seen[x] = True
    return " | ".join(seen.keys())

def _split_code_items(s: str) -> list[str]:
    if s is None:
        return []
    s = str(s)
    s = s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    s = re.sub(r"\s{2,}", " ", s).strip()
    # '|' または ',' で分割、無ければ1件
    if "|" in s or "," in s:
        parts = re.split(r"[|,]+", s)
        return [p.strip() for p in parts if p.strip()]
    return [s]

def normalize_assignee_code_cell(value) -> str:
    items: list[str] = []
    if value is None:
        items = []
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            items.extend(_split_code_items(v))
    elif isinstance(value, str):
        items = _split_code_items(value)
    else:
        items = [str(value).strip()]
    seen = OrderedDict()
    for x in items:
        x = x.strip()
        if x and x not in seen:
            seen[x] = True
    return " | ".join(seen.keys())

def _clean_inventor_name(s: str) -> str:
    """発明者名の末尾ピリオドを削除（他はそのまま）"""
    return re.sub(r"\.+$", "", str(s).strip()).strip()

def _split_inventor_items(s: str) -> list[str]:
    """
    発明者名の分割：
    - 改行/タブはスペース化、複数スペースは1つへ
    - '|' があればそれで分割
    - なければ 1 件として扱う（空白では分割しない）
    """
    if s is None:
        return []
    s = str(s)
    s = s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    s = re.sub(r"\s{2,}", " ", s).strip()
    if "|" in s:
        return [p.strip() for p in s.split("|") if p.strip()]
    return [s]

def normalize_inventor_cell(value) -> str:
    """
    INVENTOR_NAME を正規化：
    - 末尾 '.' 削除
    - 重複除去（順序保持）
    - ' | ' 連結
    - 入力が list/tuple/set/str/その他 いずれでも可
    """
    items: list[str] = []
    if value is None:
        items = []
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            items.extend(_split_inventor_items(v))
    elif isinstance(value, str):
        items = _split_inventor_items(value)
    else:
        items = [str(value).strip()]

    cleaned = [_clean_inventor_name(x) for x in items if str(x).strip()]
    seen = OrderedDict()
    for x in cleaned:
        if x and x not in seen:
            seen[x] = True
    return " | ".join(seen.keys())

# =========================================================
# クレームテキスト抽出ユーティリティ（/document/json 用）
#   ※ 既存 strip_xml_tags() などは後方互換のため残置
# =========================================================
def strip_xml_tags(s: str) -> str:
    """
    タグ除去ユーティリティの最後に「行頭ゼロ埋め見出し → 非ゼロ埋め」正規化を追加。
    """
    if s is None:
        return ""
    txt = str(s)
    # エスケープされた <...> を先に除去（必要に応じて）
    txt = re.sub(r"&lt;[^&gt;]+&gt;", " ", txt)
    # 実タグ除去
    txt = re.sub(r"<[^>]+>", " ", txt)
    # ホワイトスペース整形
    txt = re.sub(r"\s+", " ", txt).strip()
    # 行頭のゼロ埋め番号 "0001." / "0001)" / "0001," → "1."
    txt = re.sub(r"(?m)^\s*0+(\d+)(\s*[\.,，,．\)])", r"\1\2", txt)
    return txt

# def strip_xml_tags(s: str) -> str:
#     if s is None:
#         return ""
#     txt = str(s)

#     # (0) まずは「逆スラ付きの < / >」を素の < / > に正規化（1個以上の \ を削る）
#     #   例: "\<tsip:img .../\>" → "<tsip:img .../>"
#     txt = re.sub(r"\\+(?=<)", "", txt)   # '<' の直前の連続バックスラッシュを削除
#     txt = re.sub(r"\\+(?=>)", "", txt)   # '>' の直前の連続バックスラッシュを削除

#     # (A) エンティティ &lt;...&gt; を保険で除去
#     txt = re.sub(r"&lt;[^&gt;]+&gt;", " ", txt)

#     # (B) HTML エンティティを実体へ（&lt; → < など）
#     txt = html.unescape(txt)

#     # (B.1) アンエスケープ後にも逆スラが残る可能性があるので再度正規化
#     txt = re.sub(r"\\+(?=<)", "", txt)
#     txt = re.sub(r"\\+(?=>)", "", txt)

#     # (C) ★ 項番注入：
#     #   - <claim-text num="1"> / <claim n="1"> / <clm id="1"> を拾う
#     #   - Clarivate 特有の tsip:claimTsxm num="0001" も拾う
#     txt = re.sub(r'<\s*(?:claim|claim-text)[^>]*\bnum\s*=\s*["\']?(\d{1,3})["\']?[^>]*>',
#                  r'\1. ', txt, flags=re.IGNORECASE)
#     txt = re.sub(r'<\s*(?:claim|clm)[^>]*\b(?:n|id)\s*=\s*["\']?(\d{1,3})["\']?[^>]*>',
#                  r'\1. ', txt, flags=re.IGNORECASE)
#     txt = re.sub(r'<\s*tsip:claimTsxm[^>]*\bnum\s*=\s*["\']?0*?(\d{1,3})["\']?[^>]*>',
#                  r'\1. ', txt, flags=re.IGNORECASE)

#     # (D) ★ タグ除去を 3種すべてに：
#     #   1) 実体 <...>
#     txt = re.sub(r"<[^>]+>", " ", txt)
#     #   2) エンティティ &lt;...&gt;（保険）
#     txt = re.sub(r"&lt;[^&gt;]+&gt;", " ", txt)
#     #   3) 逆スラ付き \<...\>（保険・最後に掃除）
#     txt = re.sub(r"\\<[^>]+\\>", " ", txt)

#     # (E) 空白正規化 & トリム
#     txt = re.sub(r"\s+", " ", txt).strip()
#     return txt


# def _extract_english_plain(val) -> str:
def _extract_english_plain(val, english_only: bool = True) -> str:
    if val is None:
        return ""

    if isinstance(val, str):
        return strip_xml_tags(val)

    if isinstance(val, list):
        parts = []
        for x in val:
            if x is None:
                continue
            if isinstance(x, str):
                s = strip_xml_tags(x).strip()
                if s and s.lower() not in {"orig","en","fr","de","es","jp"}: # and not s.isdigit():
                    parts.append(s)
            elif isinstance(x, (list, dict)):
                t = _extract_english_plain(x, english_only=english_only)
                if t:
                    parts.append(t)
            else:
                s = strip_xml_tags(str(x)).strip()
                if s and not s.isdigit():
                    parts.append(s)
        return " ".join([p for p in parts if p])

    elif isinstance(val, dict):
        # 参考: _extract_english_claim_items がメインなので軽く整形
        if "orig" in val and isinstance(val["orig"], dict) and "en" in val["orig"]:
            return _extract_english_plain(val["orig"]["en"], english_only=english_only)
        if "en" in val:
            return _extract_english_plain(val["en"], english_only=english_only)
        merged = " ".join(
            strip_xml_tags(str(v)).strip()
            for k, v in val.items()
            if k not in ("orig","num") and isinstance(v, (str,int,float))
        )
        return keep_english_sentences(merged) if english_only else merged

    try:
        base = strip_xml_tags(str(val))
        return keep_english_sentences(base) if english_only else base
    except Exception:
        return ""


def _normalize_claim_leading_number(s: str) -> str:
    """
    クレーム先頭の項番表記を整える:
      - '1,' → '1.' に統一
      - '1. 1.' のような重複を '1.' に潰す
      - 全角・カンマ・括弧などのバリエーションを吸収
    """
    if not s:
        return s
    # 前後空白をまず畳む
    t = re.sub(r"\s+", " ", s).strip()
    # ★ 念のためここでも行頭の数字割れを再修復
    t = re.sub(r'(?m)^(\d)\s*\r?\n\s*(\d)(\s*[.)])', r'\1\2\3', t)

    # 1) 先頭「数字+区切り」を抽出
    #   例: '1.', '1,', '1)', '1）', '1、', '1．'
    m = re.match(r"^(\d+)\s*([.,．，、)\)])\s*", t)
    if m:
        num = m.group(1)
        rest = t[m.end():].lstrip()

        # 2) 直後に同じ番号がもう一度来る ('1. 1.' のパターン) を潰す
        m2 = re.match(r"^" + re.escape(num) + r"\s*([.,．，、)\)])\s*", rest)
        if m2:
            rest = rest[m2.end():].lstrip()

        # 3) 先頭番号の区切りは常に '.' に正規化
        t = f"{num}. {rest}"

    # 4) まれに "1 , ..." のような表記が残る場合の救済（スペース+カンマ）
    t = re.sub(r"^(\d+)\s*,\s*", r"\1. ", t)

    return t


def normalize_claim_text(text: str) -> str:
    if not text:
        return text

    # ① 1 . → 1.
    text = re.sub(r'(\d)\s+\.', r'\1.', text)

    # ② 1\n0. → 10.
    text = re.sub(r'(\d)\s*\n\s*(\d\.)', r'\1\2', text)

    # ③ 1\n2\n3. → 123.
    while re.search(r'(\d)\s*\n\s*(\d)', text):
        text = re.sub(r'(\d)\s*\n\s*(\d)', r'\1\2', text)

    return text

_SPLIT_AT_CLAIM_HEAD = re.compile(r"(?m)^(?=\s*\d{1,3}\s*[.)．]\s+)") # 旧（残置・未使用）

def _is_lang_token(s: str) -> bool:
    return str(s).strip().lower() in {"en","orig","ja","jp","zh","de","fr","es"}
def _is_pure_number(s: str) -> bool:
    return bool(re.fullmatch(r"\d{1,4}", str(s).strip()))
def _is_pubnum_like(s: str) -> bool:
    t = str(s).strip().upper()
    return bool(
        re.fullmatch(r"(WO|US|JP|EP|CN|KR)[0-9A-Z]+", t) or
        re.fullmatch(r"[A-Z]{2}\d{6,}[A-Z0-9]*", t)
    )
def _is_noise(s: str) -> bool:
    t = str(s).strip()
    if not t:
        return True
    if _is_lang_token(t) or _is_pure_number(t) or _is_pubnum_like(t):
        return True
    if len(t) <= 3 and not re.search(r"[A-Za-z]", t):
        return True
    return False

# =========================================================
# ★ 新規：XML 断片の安全パース（名前空間＋裸の山括弧サニタイズ）
# =========================================================
def _parse_tsxm(xml_text_escaped: str) -> ET.Element | None:
    """
    ＜重要＞ &lt;...&gt; を実体化 → <root> でラップ → Element を返す。
    本文中の “タグではない <” は &lt; に強制エスケープ（'>' は触らない）。
    """
    if not xml_text_escaped:
        return None
    # 1) 実体化（×2：二重エスケープ対策）
    real = html.unescape(str(xml_text_escaped)).strip()
    real = html.unescape(real)
    # 2) XML 1.0 非許可制御文字を除去
    real = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", " ", real)
    if "<" not in real:
        return None
    # 3) 迷子の & を正規化
    real = re.sub(r"&(?!(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);)", "&amp;", real)
    # 4) タグっぽくない “裸の <” だけを &lt; に（'>' は触らない）
    real = re.sub(r"<(?!(?:/?[A-Za-z]|!--))", "&lt;", real)
    # 5) 未宣言 prefix を動的検出し、xmlns:prefix を root に付与（※ xmlns も除外）
    tag_prefixes  = set(re.findall(r'<\s*([A-Za-z_][\w\-.]*):', real))
    attr_prefixes = set(re.findall(r'([A-Za-z_][\w\-.]*):[A-Za-z_][\w\-.]*=', real))
    prefixes = (tag_prefixes | attr_prefixes) - {"tsip", "tsxm", "xml", "xmlns"}
    extra_ns = " ".join(f"xmlns:{p}='urn:auto-ns:{p}'" for p in sorted(prefixes))
    wrapped = (
        f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}' {extra_ns}>{real}</root>"
        if extra_ns else
        f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}'>{real}</root>"
    )
    try:
        return ET.fromstring(wrapped.encode("utf-8"))
    except ET.ParseError:
        try:
            real2 = real[real.find("<"):]
            wrapped2 = (
                f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}' {extra_ns}>{real2}</root>"
                if extra_ns
                else f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}'>{real2}</root>"
            )
            return ET.fromstring(wrapped2.encode("utf-8"))
        except ET.ParseError as e2:
            _, col = getattr(e2, "position", (1, 0))
            preview = wrapped2[max(0, col-60):col+60]
            printp(f"[XML-ERROR] not well-formed at col={col}; around=...{preview}...")
            raise


# def _parse_tsxm(xml_text_escaped: str) -> ET.Element | None:
#     """
#     &lt;...&gt; を実体化 → <root> でラップ → Element を返す。
#     本文中にある「タグではない」裸の '<' '>' は &lt; / &gt; に強制エスケープ。
#     """
#     if not xml_text_escaped:
#         return None
#     # real = html.unescape(str(xml_text_escaped)).strip()
#     # # XML 1.0 非許可制御文字を除去
#     # # real = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", " ", real)
#     # # 二重エスケープ対策（&amp;lt; → &lt; → <、&amp;gt; → &gt; → >）
#     # real = html.unescape(real)
#     # if "<" not in real:
#     #     return None
#     # # 迷子の & を先に正規化
#     # real = re.sub(r"&(?!(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);)", "&amp;", real)
#     # # # タグっぽくない裸の < / > を強制エスケープ（比較記号など）
#     # # real = re.sub(r"<(?!(?:/?[A-Za-z]|!--))", "&lt;", real)
#     # # real = re.sub(r"(?<!-)>", "&gt;", real)
#     # # タグっぽくない“裸の <”だけを強制エスケープ（'>' は XML テキストでは合法なので触らない）
#     # real = re.sub(r"<(?!(?:/?[A-Za-z]|!--))", "&lt;", real)    
#     # wrapped = f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}'>{real}</root>"
#     real = html.unescape(str(xml_text_escaped)).strip()
#     # 二重エスケープ対策（&amp;gt;→&gt;→> / &amp;lt;→&lt;→<）
#     real = html.unescape(real)
#     # XML 1.0 非許可制御文字を除去
#     real = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", " ", real)
#     if "<" not in real:
#         return None
#     # 迷子の & を先に正規化
#     real = re.sub(r"&(?!(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);)", "&amp;", real)
#     # タグっぽくない “裸の <” だけを強制エスケープ（'>' は触らない）
#     real = re.sub(r"<(?!(?:/?[A-Za-z]|!--))", "&lt;", real)

#     # --- 未宣言の ns:prefix を動的に検出して xmlns:prefix を追加 ---
#     # タグ名に使われるプレフィックス
#     tag_prefixes  = set(re.findall(r'<\s*([A-Za-z_][\w\-.]*):', real))
#     # 属性名に使われるプレフィックス（例: cals:frame="none"）
#     attr_prefixes = set(re.findall(r'[\s{]([A-Za-z_][\w\-.]*):[A-Za-z_][\w\-.]*=', real))
#     prefixes = (tag_prefixes | attr_prefixes) - {"tsip", "tsxm", "xml"}
#     # ラッパーに付ける追加宣言を作成（URI はダミーでOK）
#     extra_ns = " ".join(f"xmlns:{p}='urn:auto-ns:{p}'" for p in sorted(prefixes))

#     # tsxm を既定NS、tsip を prefix 宣言。動的に見つけた prefix も追加。
#     if extra_ns:
#         wrapped = f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}' {extra_ns}>{real}</root>"
#     else:
#         wrapped = f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}'>{real}</root>"
#     try:
#         return ET.fromstring(wrapped.encode("utf-8"))
#     except ET.ParseError:
#         try:
#             # real2 = real[real.find("<"):]
#             # wrapped2 = f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}'>{real2}</root>"
#             real2 = real[real.find("<"):]
#             # リトライ時も同じ宣言を付ける
#             if extra_ns:
#                 wrapped2 = f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}' {extra_ns}>{real2}</root>"
#             else:
#                 wrapped2 = f"<root xmlns:tsip='{NS['tsip']}' xmlns='{NS['tsxm']}'>{real2}</root>"
#             return ET.fromstring(wrapped2.encode("utf-8"))
#         except ET.ParseError as e2:
#             _, col = getattr(e2, "position", (1, 0))
#             preview = wrapped2[max(0, col-60):col+60]
#             printp(f"[XML-ERROR] not well-formed at col={col}; around=...{preview}...")
#             raise

# =========================================================
# ★ 新規：先頭番号正規化
# =========================================================
def _normalize_leading_number(s: str) -> str:
    if not s:
        return s
    t = re.sub(r"\s+", " ", s).strip()
    m = re.match(r"^(\d+)\s*([.,．，、)\)])\s*", t)
    if m:
        num = m.group(1)
        rest = t[m.end():].lstrip()
        m2 = re.match(r"^" + re.escape(num) + r"\s*([.,．，、)\)])\s*", rest)
        if m2:
            rest = rest[m2.end():].lstrip()
        t = f"{num}. {rest}"
    t = re.sub(r"^(\d+)\s*,\s*", r"\1. ", t)
    return t

# =========================================================
# ★ 新規：XML→要素単位抽出（claim-text / claim / clm）
# =========================================================
def extract_first_claim_texts_from_xml(xml_text_escaped: str) -> list[str]:
    """
    XML（tsip/tsxm 名前空間）を要素単位で抽出し、属性番号を本文の“見た目番号”より優先。
    """
    root = _parse_fragment_as_root(xml_text_escaped or "")
    out: list[str] = []
    # tsip:claimTsxm / tsxm:claim-text / tsxm:claim / tsxm:clm を拾う
    for el in _findall_claim_elements(root):
        raw_num = (el.get("num")
                   or el.get("n")
                   or el.get(f"{{{NS['tsip']}}}no")
                   or el.get("id")
                   or "").strip()
        num = _norm_number(raw_num)
        body = _cleanup_body("".join(el.itertext()))
        if num:
            # 本文先頭の重複ヘッダ（<b>num</b>. / num. など）を剥がす
            body = _rm_duplicate_leading_number(body, num)
            # 範囲（例: "17-18"）なら展開
            if re.match(r"^\d+\s*-\s*\d+$", num):
                a, b = map(int, re.split(r"\s*-\s*", num))
                for n in range(a, b + 1):
                    out.append(f"{n}. {body}")
                continue
            body = f"{num}. {body}"
        if body:
            out.append(body)

    # 要素が全く取れない場合のみ全文分割（フォールバック）
    if not out:
        base = _cleanup_body("".join(root.itertext()))
        split_re = re.compile(r"(?m)(?<![A-Za-z\-\(])(?=\s*\d{1,4}\s*[.)．,，]\s+)")
        chunks = split_re.split(base)
        for c in chunks:
            t = c.strip()
            if t:
                out.append(t)
    return out

# def extract_first_claim_texts_from_xml(xml_text_escaped: str) -> list[str]:
#     root = _parse_tsxm(xml_text_escaped)
#     if root is None:
#         # プレーンテキスト救済
#         t = html.unescape(str(xml_text_escaped))
#         t = re.sub(r"\s*\n\s*", " ", t)
#         t = re.sub(r"\s{2,}", " ", t).strip()
#         # （A 8.）など式番号割れ補正
#         t = re.sub(r"\(([A-Z]{1,3})\s+(\d+)\.", r"(\1\2.", t)
#         t = re.sub(r"\((CA-)\s+(\d+)\.", r"(\1\2.", t, flags=re.IGNORECASE)
#         t = re.sub(r"([(\-A-Za-z])\s+(\d+)\.", r"\1\2.", t)
#         # t = _normalize_leading_number(t)
#         return [t] if t else []

#     # out: list[str] = []

#     # # 要素優先（見つからない場合のみ全文分割）
#     # for el in root.findall(".//tsxm:claim-text | .//tsxm:claim | .//tsxm:clm", NS):
#     #     num  = el.get("num") or el.get("n") or el.get("id")
#     #     text = "".join(el.itertext())
#     #     text = _cleanup_body(text)
#     #     if num and not text.startswith(num):
#     #         text = f"{num}. {text}"
#     #     # text = _normalize_leading_number(text)
#     #     if text:
#     #         out.append(text)
#     out: list[str] = []
#     # ★ tsip:claimTsxm も明示的に対象にする
#     tags = ("tsxm:claim-text", "tsxm:claim", "tsxm:clm", "tsip:claimTsxm")
#     elements = []
#     for tg in tags:
#         elements.extend(root.findall(f".//{tg}", NS))
#     for el in elements:
#         num = el.get("num") or el.get("n") or el.get("id") or el.get(f"{{{NS['tsip']}}}no")
#         # id="CLM-00015" などから末尾数字を抽出
#         if num and not str(num).isdigit():
#             m = re.search(r"(\d+)$", str(num))
#             num = m.group(1) if m else ""
#         # 先頭ゼロを除去（"0001"→"1"）
#         if num and str(num).isdigit():
#             num = re.sub(r"^0+","", str(num)) or "0"
#         text = "".join(el.itertext())
#         text = _cleanup_body(text)
#         # 本文に同じ番号（ゼロなし）が付いていれば重複ヘッドを剥がす
#         if num:
#             text = re.sub(rf"^\s*0*{re.escape(num)}\s*[.)]\s*", "", text)
#         if num and not re.match(rf"^\s*{re.escape(num)}\s*[.)]\s+", text):
#             text = f"{num}. {text}"
#         if text:
#             out.append(text)
#     # for el in elements:
#     #     # 可能な限り 'num' を使い、無ければ tsip:no、id 末尾などから補完
#     #     num = el.get("num") or el.get("n") or el.get("id")
#     #     if not num:
#     #         num = el.get(f"{{{NS['tsip']}}}no")  # tsip:no
#     #     if num and not num.isdigit():
#     #         # 例: id="CLM-00015" → "15"
#     #         m = re.search(r"(\d{1,3})$", str(num))
#     #         num = m.group(1) if m else ""

#     #     text = "".join(el.itertext())
#     #     text = _cleanup_body(text)  # 改行・不可視空白の整形
#     #     if num and not text.lstrip().startswith(str(num)):
#     #         text = f"{num}. {text}"
#     #     if text:
#     #         out.append(text)

#     if not out: # 要素が全く拾えない特殊ケースのみ旧フォールバックへ
#         base = "".join(root.itertext())
#         base = _cleanup_body(base)
#         # 偽見出し抑止つき分割（"<" は参照しない）
#         split_re = re.compile(r"(?m)(?<![A-Za-z\-\(])(?=\s*\d{1,3}\s*[.)．]\s+)")
#         chunks = split_re.split(base)
#         for c in chunks:
#             t = c.strip() # _normalize_leading_number(c.strip())
#             if t:
#                 out.append(t)
#     return out

# =========================================================
# ★ 新規：XML/プレーン統合抽出（1件→配列）
# =========================================================
def _extract_from_xml_or_plain(s: str) -> list[str]:
    """
    先にアンエスケープ→ '<' 判定で XML 経路に必ず乗せる。
    """
    # s = "" if s is None else str(s)
    # s_unesc = html.unescape(s)
    # if "<" in s_unesc and "claim" in s_unesc:
    #     return extract_first_claim_texts_from_xml(s_unesc)
    # t = s_unesc
    s = "" if s is None else str(s)
    # XML 経路の判定は「タグ専用アンエスケープ」後に行う（& は展開しない）
    s_tags = _safe_unescape_tags(s)
    if "<" in s_tags and "claim" in s_tags:
        return extract_first_claim_texts_from_xml(s_tags)
    # プレーン救済側は従来どおりで OK（こちらでは html.unescape 可）
    t = html.unescape(s)
    # （以下は従来どおりのプレーン救済）
    t = re.sub(r"\s*\n\s*", " ", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    t = re.sub(r"\(([A-Z]{1,3})\s+(\d+)\.", r"(\1\2.", t)
    t = re.sub(r"\((CA-)\s+(\d+)\.", r"(\1\2.", t, flags=re.IGNORECASE)
    t = re.sub(r"([\-A-Za-z])\s+(\d+)\.", r"\1\2.", t)
    return [t] if t else []

# def _extract_from_xml_or_plain(s: str) -> list[str]:
# #     s = "" if s is None else str(s)
# #     # if "<" in s:
# #     # if "&lt;" in s:
# #     # ★ 判定は実体 "<" 基準に統一（test_claim_get.py と同じ）
# #     if "<" in s:        
# #         return extract_first_claim_texts_from_xml(s)
# # # -     t = html.unescape(s)
# # # -     t = re.sub(r"\s*\n\s*", " ", t)
# #     t = html.unescape(s)
#     s = "" if s is None else str(s)
#     # ★ 先にアンエスケープしてから "<" 判定（←ここが肝）
#     s_unesc = html.unescape(s)
#     if "<" in s_unesc:
#         return extract_first_claim_texts_from_xml(s_unesc)
#     t = s_unesc
#     # 1) ★ 数字の途中改行を先に連結（例: "1 \r\n 0." → "10." / "12 \n 3)" → "123)"）
#     # t = re.sub(r'(?<=\d)\s*\r?\n\s*(?=\d)', '', t)
#     t = re.sub(r'(?<=\d)\s*(?:\r?\n|\\r?\\n)\s*(?=\d)', '', t)
#     # 2) 残りの改行はスペースに畳む（既存動作と同じ）
#     t = re.sub(r"\s*\n\s*", " ", t)
#     t = re.sub(r"\s{2,}", " ", t).strip()
#     t = re.sub(r"\((\[A-Z\]{1,3})\s+(\d+)\.", r"(\1\2.", t)
#     t = re.sub(r"\((CA-)\s+(\d+)\.", r"(\1\2.", t, flags=re.IGNORECASE)
#     t = re.sub(r"([\-A-Za-z])\s+(\d+)\.", r"\1\2.", t)
#     # t = _normalize_claim_leading_number(t)
#     return [t] if t else []


# =========================================================
# ★ 新規：FIRST / INDEPENDENT / CLAIMS の英語抽出器
# =========================================================
def pick_first_claim_en(first_claim_raw) -> list[str]:
    if first_claim_raw is None:
        return []
    if isinstance(first_claim_raw, dict):
        if "en" in first_claim_raw and not isinstance(first_claim_raw["en"], dict):
            return extract_first_claim_texts_from_xml(first_claim_raw["en"])
        orig = first_claim_raw.get("orig")
        if isinstance(orig, dict) and "en" in orig:
            return extract_first_claim_texts_from_xml(orig["en"])
        out = []
        for v in first_claim_raw.values():
            if isinstance(v, (str, int, float)):
                out.extend(extract_first_claim_texts_from_xml(str(v)))
        return out
    if isinstance(first_claim_raw, list):
        out = []
        for x in first_claim_raw:
            out.extend(pick_first_claim_en(x))
        seen = OrderedDict()
        for t in out:
            if t and t not in seen:
                seen[t] = True
        return list(seen.keys())
    if isinstance(first_claim_raw, str):
        return extract_first_claim_texts_from_xml(first_claim_raw)
    return extract_first_claim_texts_from_xml(str(first_claim_raw))

def pick_independent_claims_en(indep_raw) -> list[str]:
    """
    独立請求項：INDEX を絶対参照。本文先頭の重複番号は剥がす。
    """
    if indep_raw is None:
        return []
    out: list[str] = []
    # list[dict] も dict（単一）も対応
    items = indep_raw if isinstance(indep_raw, list) else [indep_raw]
    for x in items:
        if not isinstance(x, dict):
            continue
        lang = str(x.get("LANGUAGE", "")).strip().upper()
        if lang not in ("", "EN"):
            continue
        idx = _norm_number(str(x.get("INDEX", "")).strip())
        raw = (x.get("XML") or x.get("TEXT") or x.get("CLAIM") or x.get("CLAIM_TEXT") or "")
        s = str(raw).strip()
        # XML 断片か（実タグ or 二重エスケープ）
        has_xml = ("claim" in s.lower()) and ("<" in s or "&lt;" in s)
        if has_xml:
            root = _parse_fragment_as_root(s)
            el = _find_first_claim_element(root)
            text = _cleanup_body("".join(el.itertext())) if el is not None else _cleanup_body(re.sub(r"<[^>]+>", " ", s))
        else:
            # HTML タグ（<b>, <br> 等）を除去してプレーンテキストにする
            text = _cleanup_body(re.sub(r"<[^>]+>", " ", s))
        if idx:
            text = _rm_duplicate_leading_number(text, idx)
            text = f"{idx}. {text}".strip()
        if text:
            out.append(text)
    # 重複除去（順序保持）
    seen, uniq = set(), []
    for t in out:
        if t not in seen:
            seen.add(t); uniq.append(t)
    return uniq

# def pick_independent_claims_en(indep_raw) -> list[str]:
#     if indep_raw is None:
#         return []
#     out: list[str] = []
#     if isinstance(indep_raw, list):
#         for x in indep_raw:
#             # if not isinstance(x, dict):
#             #     out.extend(_extract_from_xml_or_plain(str(x)))
#             #     continue
#             # lang = str(x.get("LANGUAGE","")).strip().upper()
#             # if lang not in ("", "EN"):
#             #     continue
#             # body = x.get("XML") or x.get("TEXT") or x.get("CLAIM") or x.get("CLAIM_TEXT") or ""
#             # out.extend(_extract_from_xml_or_plain(str(body)))
#             if not isinstance(x, dict):
#                 out.extend(_extract_from_xml_or_plain(str(x)))
#                 continue
#             lang = str(x.get("LANGUAGE","")).strip().upper()
#             if lang not in ("", "EN"):
#                 continue
#             body = x.get("XML") or x.get("TEXT") or x.get("CLAIM") or x.get("CLAIM_TEXT") or ""
#             idx_raw = str(x.get("INDEX","")).strip()
#             # INDEX を "00015" → "15" に正規化
#             idx = re.sub(r"^0+","", idx_raw) if idx_raw.isdigit() else idx_raw
#             items = _extract_from_xml_or_plain(str(body))
#             for it in items:
#                 t = (it or "").strip()
#                 if not t:
#                     continue
#                 # 既に同じ番号で始まっていなければ、INDEX を前置
#                 if idx and re.match(rf"^\s*{re.escape(idx)}\s*[.)]\s+", t) is None:
#                     t = f"{idx}. {t}"
#                 out.append(t)
#     elif isinstance(indep_raw, dict):
#         body = indep_raw.get("XML") or indep_raw.get("TEXT") or indep_raw.get("CLAIM") or indep_raw.get("CLAIM_TEXT") or ""
#         # out.extend(_extract_from_xml_or_plain(str(body)))
#         idx_raw = str(indep_raw.get("INDEX","")).strip()
#         idx = re.sub(r"^0+","", idx_raw) if idx_raw.isdigit() else idx_raw
#         items = _extract_from_xml_or_plain(str(body))
#         for it in items:
#             t = (it or "").strip()
#             if not t:
#                 continue
#             if idx and re.match(rf"^\s*{re.escape(idx)}\s*[.)]\s+", t) is None:
#                 t = f"{idx}. {t}"
#             out.append(t)
#     else:
#         out.extend(_extract_from_xml_or_plain(str(indep_raw)))
#     seen, uniq = OrderedDict(), []
#     for t in out:
#         t2 = (t or "").strip()
#         if t2 and t2 not in seen:
#             seen[t2] = True
#             uniq.append(t2)
#     return uniq

def _collect_lang_en_from_claims_container(c: dict) -> list[str]:
    if not isinstance(c, dict):
        return []
    seeds: list[str] = []
    for path in (("mat","en"), ("pct","en"), ("orig","en"), ("en",)):
        cur, ok = c, True
        for key in path:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                ok = False; break
        if not ok:
            continue
        if isinstance(cur, list):
            seeds.extend([str(v) for v in cur if v])
        elif cur:
            seeds.append(str(cur))
    return seeds

def pick_all_claims_en(claims_container: dict, prefer: str = "orig") -> list[str]:
    """
    全請求項：orig/mat の en 配列を処理。XML をアンエスケープして要素単位で抽出。
    先頭ゼロ除去・重複ヘッダ除去・範囲 num 展開に対応。
    """
    if claims_container is None:
        return []
    # 英語を持つ最初のコンテナを採用する（orig に英語がなければ mat へ進む）
    arr = []
    for key in OrderedDict.fromkeys((prefer, "orig", "mat")):
        src = claims_container.get(key)
        if isinstance(src, dict):
            arr = src.get("en") or src.get("EN") or []
            if arr:
                break
    out: list[str] = []
    for item in arr:
        s = str(item).strip()
        # XML 断片か（実タグ or 二重エスケープ）
        has_xml = ("claim" in s.lower()) and ("<" in s or "&lt;" in s)
        if not has_xml:
            # プレーン救済（まれ）
            t = _cleanup_body(s)
            m = re.match(r"^\s*(\d{1,4})\s*[.)．,，]\s*(.*)$", t)
            if m:
                num = _norm_number(m.group(1))
                body = m.group(2).strip()
                out.append(f"{num}. {body}")
            elif t:
                out.append(t)
            continue
        root = _parse_fragment_as_root(s)
        for el in _findall_claim_elements(root):
            raw_num = (el.get("num")
                       or el.get("n")
                       or el.get(f"{{{NS['tsip']}}}no")
                       or el.get("id")
                       or "").strip()
            num = _norm_number(raw_num)
            body = _cleanup_body("".join(el.itertext()))
            if num:
                body = _rm_duplicate_leading_number(body, num)
                if re.match(r"^\d+\s*-\s*\d+$", num):
                    a, b = map(int, re.split(r"\s*-\s*", num))
                    for n in range(a, b + 1):
                        out.append(f"{n}. {body}")
                    continue
                out.append(f"{num}. {body}")
            elif body:
                out.append(body)
    # 最終クリーニング
    out = [_cleanup_body(t) for t in out if t and t.strip()]
    return out

# def pick_all_claims_en(claims_raw) -> list[str]:
#     if claims_raw is None:
#         return []
#     out: list[str] = []
#     if isinstance(claims_raw, dict):
#         for s in _collect_lang_en_from_claims_container(claims_raw):
#             out.extend(_extract_from_xml_or_plain(s))
#     elif isinstance(claims_raw, list):
#         for x in claims_raw:
#             if isinstance(x, dict):
#                 for s in _collect_lang_en_from_claims_container(x):
#                     out.extend(_extract_from_xml_or_plain(s))
#             else:
#                 out.extend(_extract_from_xml_or_plain(str(x)))
#     else:
#         out.extend(_extract_from_xml_or_plain(str(claims_raw)))
#     seen, uniq = OrderedDict(), []
#     for t in out:
#         t2 = (t or "").strip()
#         if t2 and t2 not in seen:
#             seen[t2] = True
#             uniq.append(t2)
#     return uniq


def _extract_english_from_lang_container(d: dict) -> list[str]:
    """claims の言語コンテナから英語だけを抽出（mat/pct/orig/en をホワイトリスト）"""
    out: list[str] = []
    mat = d.get("mat")
    if isinstance(mat, dict) and "en" in mat:
        v = mat["en"]; out.extend(v if isinstance(v, list) else [v])
    pct = d.get("pct")
    if isinstance(pct, dict) and "en" in pct:
        v = pct["en"]; out.extend(v if isinstance(v, list) else [v])
    orig = d.get("orig")
    if isinstance(orig, dict) and "en" in orig:
        v = orig["en"]; out.extend(v if isinstance(v, list) else [v])
    if "en" in d and not isinstance(d["en"], dict):
        v = d["en"]; out.extend(v if isinstance(v, list) else [v])
    return [x for x in out if x]

def _extract_english_claim_items(val) -> list[str]:
    """
    CLAIMS 値から英語クレームを '1件=1要素' に抽出して返す。
      - list  : 要素ごとにクレンジング→英語判定→採用
      - dict  : 英語コンテナ（mat/pct/orig/en）のみ探索
      - str   : 行頭の「番号 + '.'/')'」のみを境界に分割（カンマでは分割しない）
    """
    def _clean_and_keep_en(s: str) -> str:
        s0 = strip_xml_tags(s)
        t = keep_english_sentences(s0)
        if not t:
            # ★ 救済：英語文だけ抽出できなかった場合は CJK を間引いて使用
            t = re.sub(_CJK_RE, "", s0)
            t = re.sub(r"\s+", " ", t).strip()
        return _normalize_claim_leading_number(t)
        # s = strip_xml_tags(s)
        # s = keep_english_sentences(s)
        # return _normalize_claim_leading_number(s)

    if val is None:
        return []

    # A) list
    if isinstance(val, list):
        buf = []
        for x in val:
            if x is None or _is_noise(x):  # EN/orig/孤立数字/公報番号などを先に弾く
                continue
            if isinstance(x, (str, int, float)):
                t = _clean_and_keep_en(str(x))
                if t and not _is_noise(t) and not _has_cjk(t):
                    buf.append(t)
            elif isinstance(x, (list, dict)):
                buf.extend(_extract_english_claim_items(x))
        # 重複除去（順序保持）
        seen, uniq = set(), []
        for it in buf:
            it2 = it.strip()
            if not it2 or _is_noise(it2) or _has_cjk(it2):
                continue
            if it2 not in seen:
                seen.add(it2); uniq.append(it2)
        # print("A) list抽出）")        
        return uniq

    # B) dict（英語だけホワイトリスト抽出）
    if isinstance(val, dict):
        buf = []
        # ① Document API の典型: {'INDEX': '1', 'LANGUAGE': 'EN', 'XML': '...'}
        if ("XML" in val) or ("TEXT" in val) or ("CLAIM" in val) or ("CLAIM_TEXT" in val):
            lang = str(val.get("LANGUAGE", "")).strip().upper()
            if (not lang) or (lang == "EN"):
                raw = val.get("XML") or val.get("TEXT") or val.get("CLAIM") or val.get("CLAIM_TEXT") or ""
                t = str(raw) #_clean_and_keep_en(str(raw))
                if t and not _has_cjk(t):
                    buf.append(t)
        else:
            # ② 従来の言語コンテナ（mat/pct/orig/en）にも対応
            seeds = _extract_english_from_lang_container(val)
            for v in seeds:
                if v is None:
                    continue
                t = str(v) #_clean_and_keep_en(str(v))
                if t and not _has_cjk(t):
                    buf.append(t)
        # seeds = _extract_english_from_lang_container(val)
        # buf = []
        # for v in seeds:
        #     if v is None:
        #         continue
        #     t = _clean_and_keep_en(str(v))
        #     if t and not _has_cjk(t):
        #         buf.append(t)
        seen, uniq = set(), []
        for it in buf:
            it2 = it.strip()
            if not it2 or _is_noise(it2) or _has_cjk(it2):
                continue
            if it2 not in seen:
                seen.add(it2); uniq.append(it2)
        # print("B) dict（英語だけホワイトリスト抽出）")
        return uniq

    # C) str（最後の手段）：行頭アンカーでのみ分割
    if isinstance(val, str):
        base = val #_clean_and_keep_en(val)
        # if not base or _is_noise(base) or _has_cjk(base):
        # 念のため属性由来の "num=12" が残っていれば注入
        base = re.sub(r'\bnum\s*=\s*(\d{1,3})\b', r'\1. ', base, flags=re.IGNORECASE)
        if not base or _is_noise(base):
            return []
        chunks = _SPLIT_AT_CLAIM_HEAD.split(base)
        rebuilt = []
        for ck in chunks:
            ck2 = ck.strip()
            if not ck2:
                continue
            ck2 = _normalize_claim_leading_number(ck2)
            if ck2 and not _is_noise(ck2) and not _has_cjk(ck2):
                rebuilt.append(ck2)
        seen, uniq = set(), []
        for it in rebuilt:
            if it not in seen:
                seen.add(it); uniq.append(it)
        # print("C) str（最後の手段）：行頭アンカーでのみ分割")        
        return uniq

    return []

# 2) CJK を弾く厳密な英語判定＋文抽出
_CJK_RE = re.compile(r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]")
def _has_cjk(s: str) -> bool:
    return bool(_CJK_RE.search(s))

def _is_mostly_english(s: str, threshold_letters: float = 0.35) -> bool:
    """
    英語判定（厳格版）：
      - CJK を1文字でも含めば False
      - 英字(A-Za-z)の比率で判定（数字・記号は加点しない）
      - 英字が最低 6 文字未満なら False（短片除去）
    """
    if not s:
        return False
    if _has_cjk(s):
        return False
    letters = re.findall(r"[A-Za-z]", s)
    visible = re.findall(r"[^\s]", s)
    if len(letters) < 3 or not visible:
        return False
    return (len(letters) / len(visible)) >= threshold_letters

def keep_english_sentences(text: str) -> str:
    """文分割して英語文のみ残す（CJK含有文は除外）"""
    if not text:
        return ""
    t = strip_xml_tags(text)
    parts = re.split(r"(?<=[.!?])\s+", t)
    kept = [p for p in parts if _is_mostly_english(p)]
    if kept:
        return " ".join(kept).strip()
    # 全文に CJK が無ければ救済採用
    return t if _is_mostly_english(t) else ""


def _extract_english_from_lang_container(d: dict) -> list[str]:
    """
    claims の言語コンテナから英語だけを抽出してリストで返す。
    想定キー：mat/pct/native/orig/en
    """
    out: list[str] = []

    # 4) 直下 en
    if "en" in d and not isinstance(d["en"], dict):
        v = d["en"]
        out.extend(v if isinstance(v, list) else [v])

    # 3) 次点：orig.en
    orig = d.get("orig")
    if isinstance(orig, dict) and "en" in orig:
        v = orig["en"]
        out.extend(v if isinstance(v, list) else [v])

    # 1) 最優先：mat.en
    mat = d.get("mat")
    if isinstance(mat, dict) and "en" in mat:
        v = mat["en"]
        out.extend(v if isinstance(v, list) else [v])

    # 2) 次点：pct.en
    pct = d.get("pct")
    if isinstance(pct, dict) and "en" in pct:
        v = pct["en"]
        out.extend(v if isinstance(v, list) else [v])


    # native.* はスキップ（ZH/JA等が入るため混入源）
    return [x for x in out if x]


# ========== /document/json で GUID → クレーム取得 ==========
def fetch_claims_by_guid(guids: list[str], api_key: str) -> dict[str, dict]:
    """
    Clarivate Patents Document API（/patents/document/json/）で、
    GUID をキーに CLAIMS / INDEPENDENT_CLAIMS / FIRST_CLAIM を取得。
    戻り値: { GUID: {"CLAIMS": "...", "INDEPENDENT_CLAIMS": "...", "FIRST_CLAIM": "..."} }
    """
    guids = [str(g).strip() for g in guids if str(g).strip()]
    if not guids:
        return {}
    hdr = _headers(api_key) | {"Accept": "application/json"}
    out: dict[str, dict] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = guids[i:i+DOC_BATCH_SIZE]
            bidx = i // DOC_BATCH_SIZE + 1
            bt   = (total + DOC_BATCH_SIZE - 1) // DOC_BATCH_SIZE
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "CLAIMS", "INDEPENDENT_CLAIMS", "FIRST_CLAIM"]
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts+1):
                try:
                    printp(f"POST DOC claims batch {bidx}/{bt} try {a}/{attempts} (size={len(chunk)})")
                    r = s.post(DOC_API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
                    r.raise_for_status()
                    try:
                        j = r.json()
                    except ValueError as e:
                        raise RuntimeError(f"DOC claims: JSON decode failed status={r.status_code} body={r.text[:300]}") from e
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        printp(f"[WARN] DOC claims: unexpected results type={type(res)}, treating as empty")
                        res = {}
                    # for guid_key, rec in res.items():                      
                    #     if VERBOSE:
                    #         # if 'INDEPENDENT_CLAIMS' in rec and rec['INDEPENDENT_CLAIMS'] and i == 0:
                    #         #     printp(f"[debug] type(INDEPENDENT_CLAIMS)={type(rec['INDEPENDENT_CLAIMS'])} "
                    #         #         f"sample={str(rec['INDEPENDENT_CLAIMS'])[:200]}")
                    #         # ★ 3フィールドの“形”を直接観察
                    #         debug_shape(rec.get("FIRST_CLAIM"),         f"{guid_key}.FIRST_CLAIM")
                    #         debug_shape(rec.get("INDEPENDENT_CLAIMS"),  f"{guid_key}.INDEPENDENT_CLAIMS")
                    #         debug_shape(rec.get("CLAIMS"),              f"{guid_key}.CLAIMS")

                    #     # first_txt    = _normalize_claim_leading_number(
                    #     #     _extract_english_plain(rec.get("FIRST_CLAIM"),english_only=True)
                    #     # )
                    #     # indep_txt    = _normalize_claim_leading_number(
                    #     #     _extract_english_plain(rec.get("INDEPENDENT_CLAIMS"),english_only=True)
                    #     # )
                    #     # claims_txt   = _normalize_claim_leading_number(
                    #     #     _extract_english_plain(rec.get("CLAIMS"),english_only=True)
                    #     # )

                    #     # 全請求項＝複数行（1件=1行）で保持
                    #     first_items  = _extract_english_claim_items(rec.get("FIRST_CLAIM"))
                    #     indep_items  = _extract_english_claim_items(rec.get("INDEPENDENT_CLAIMS"))
                    #     claim_items  = _extract_english_claim_items(rec.get("CLAIMS"))
                    #     first_txt    = "\n".join(first_items)
                    #     indep_txt    = "\n".join(indep_items)
                    #     claims_txt   = "\n".join(claim_items)
                                                
                    #     out[guid_key] = {
                    #         "CLAIMS": claims_txt or "",
                    #         "INDEPENDENT_CLAIMS": indep_txt or "",
                    #         "FIRST_CLAIM": first_txt or "",
                    #     }
                    for guid_key, rec in res.items():
                        if VERBOSE and i == 0:
                            debug_shape(rec.get("FIRST_CLAIM"),        f"{guid_key}.FIRST_CLAIM")
                            debug_shape(rec.get("INDEPENDENT_CLAIMS"), f"{guid_key}.INDEPENDENT_CLAIMS")
                            debug_shape(rec.get("CLAIMS"),             f"{guid_key}.CLAIMS")
                        # ★ 完全統合エンジン：英語のみ／1項=1行
                        first_items = pick_first_claim_en(rec.get("FIRST_CLAIM"))
                        indep_items = pick_independent_claims_en(rec.get("INDEPENDENT_CLAIMS"))
                        claim_items = pick_all_claims_en(rec.get("CLAIMS"))
                        out[guid_key] = {
                            "CLAIMS":              "\n".join(claim_items) or "",
                            "INDEPENDENT_CLAIMS":  "\n".join(indep_items) or "",
                            "FIRST_CLAIM":         "\n".join(first_items) or "",
                        }                    
                    printp(f"OK  DOC claims batch {bidx}/{bt}: got {len(res)} records (cum={len(out)})")
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    printp(f"NG  DOC claims batch {bidx}/{bt} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay); delay *= 2
                except requests.RequestException as e:
                    printp(f"NG  DOC claims batch {bidx}/{bt} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay); delay *= 2
    return out


# ========== /document/json で GUID → DWPI_ABSTRACT（nov/adv/use）取得 ==========
def fetch_abstracts_by_guid(guids: list[str], api_key: str) -> dict[str, dict]:
    """
    Clarivate Patents Document API（/patents/document/json/）で、
    GUID をキーに DWPI_ABSTRACT の NOVELTY / ADVANTAGE / USE を取得。
    戻り値: { GUID: {"NOVELTY": "...", "ADVANTAGE": "...", "USE": "..."} }
    """
    guids = [str(g).strip() for g in guids if str(g).strip()]
    if not guids:
        return {}
    hdr = _headers(api_key) | {"Accept": "application/json"}
    out: dict[str, dict] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = guids[i:i+DOC_BATCH_SIZE]
            bidx = i // DOC_BATCH_SIZE  +1
            bt   = (total + DOC_BATCH_SIZE - 1) // DOC_BATCH_SIZE
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "DWPI_ABSTRACT.NOVELTY", "DWPI_ABSTRACT.ADVANTAGE", "DWPI_ABSTRACT.USE"]
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts+1):
                try:
                    printp(f"POST DOC abstract batch {bidx}/{bt} try {a}/{attempts} (size={len(chunk)})")
                    r = s.post(DOC_API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
                    r.raise_for_status()
                    try:
                        j = r.json()
                    except ValueError as e:
                        raise RuntimeError(f"DOC abstract: JSON decode failed status={r.status_code} body={r.text[:300]}") from e
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        printp(f"[WARN] DOC abstract: unexpected results type={type(res)}, treating as empty")
                        res = {}
                    # 添付スクリプトと同様、DWPI_ABSTRACT は 'nov'/'adv'/'use' サブキー（配列）で返る前提
                    for guid_key, rec in res.items():
                        abst = rec.get("DWPI_ABSTRACT", {}) or {}
                        nov_list = abst.get("nov") or []
                        adv_list = abst.get("adv") or []
                        use_list = abst.get("use") or []
                        nov = " | ".join(strip_xml_tags(x) for x in (nov_list if isinstance(nov_list, list) else [nov_list]) if x)
                        adv = " | ".join(strip_xml_tags(x) for x in (adv_list if isinstance(adv_list, list) else [adv_list]) if x)
                        use = " | ".join(strip_xml_tags(x) for x in (use_list if isinstance(use_list, list) else [use_list]) if x)
                        out[guid_key] = {"NOVELTY": nov, "ADVANTAGE": adv, "USE": use}
                    printp(f"OK  DOC abstract batch {bidx}/{bt}: got {len(res)} records (cum={len(out)})")
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    printp(f"NG  DOC abstract batch {bidx}/{bt} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay); delay *= 2
                except requests.RequestException as e:
                    printp(f"NG  DOC abstract batch {bidx}/{bt} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay); delay *= 2
    return out


def _collect_strings(node) -> list[str]:
    out: list[str] = []
    if node is None:
        return out
    if isinstance(node, str):
        s = node.strip()
        return [s] if s else []
    if isinstance(node, dict):
        for v in node.values():
            out.extend(_collect_strings(v))
        return out
    if isinstance(node, (list, tuple, set)):
        for x in node:
            out.extend(_collect_strings(x))
        return out
    s = str(node).strip()
    return [s] if s else []


def _strip_xmlish_text(s: str) -> str:
    t = html.unescape(str(s or ""))
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _extract_author_abstract_text(author_abstracts) -> str:
    if not isinstance(author_abstracts, dict):
        vals = [_strip_xmlish_text(x) for x in _collect_strings(author_abstracts)]
        vals = [v for v in vals if v]
        return " | ".join(list(OrderedDict.fromkeys(vals)))

    preferred: list[str] = []
    for key in ("mat", "docdb", "orig", "native"):
        node = author_abstracts.get(key)
        if isinstance(node, dict):
            en_text = node.get("en")
            if en_text:
                preferred.extend(_collect_strings(en_text))
                break

    if not preferred:
        preferred = _collect_strings(author_abstracts)

    cleaned = [_strip_xmlish_text(x) for x in preferred]
    cleaned = [c for c in cleaned if c]
    return " | ".join(list(OrderedDict.fromkeys(cleaned)))


def fetch_author_abstracts_by_guid(guids: list[str], api_key: str) -> dict[str, str]:
    """
    Clarivate Patents Document API（/patents/document/json/）で、
    GUID をキーに AUTHOR_ABSTRACTS を取得して表示用文字列へ整形する。
    戻り値: { GUID: "...abstract text..." }
    """
    guids = [str(g).strip() for g in guids if str(g).strip()]
    if not guids:
        return {}
    hdr = _headers(api_key) | {"Accept": "application/json"}
    out: dict[str, str] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = guids[i:i+DOC_BATCH_SIZE]
            bidx = i // DOC_BATCH_SIZE + 1
            bt = (total + DOC_BATCH_SIZE - 1) // DOC_BATCH_SIZE
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "AUTHOR_ABSTRACTS"],
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    printp(f"POST DOC author abstract batch {bidx}/{bt} try {a}/{attempts} (size={len(chunk)})")
                    r = s.post(DOC_API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
                    r.raise_for_status()
                    try:
                        j = r.json()
                    except ValueError as e:
                        raise RuntimeError(f"DOC author abstract: JSON decode failed status={r.status_code} body={r.text[:300]}") from e
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        printp(f"[WARN] DOC author abstract: unexpected results type={type(res)}, treating as empty")
                        res = {}
                    for guid_key, rec in res.items():
                        aa = (rec or {}).get("AUTHOR_ABSTRACTS")
                        out[guid_key] = _extract_author_abstract_text(aa)
                    printp(f"OK  DOC author abstract batch {bidx}/{bt}: got {len(res)} records (cum={len(out)})")
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    printp(f"NG  DOC author abstract batch {bidx}/{bt} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay); delay *= 2
                except requests.RequestException as e:
                    printp(f"NG  DOC author abstract batch {bidx}/{bt} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay); delay *= 2
    return out


def _to_text_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(x).strip() for x in value if str(x).strip()]
    s = str(value).strip()
    return [s] if s else []


def _normalize_priority_date(date_value: str) -> str:
    """優先日を YYYYMMDD に寄せる（数字以外を除去）。"""
    digits = re.sub(r"\D", "", str(date_value or ""))
    if len(digits) >= 8:
        return digits[:8]
    return digits


def _format_priorities_cell(priorities_value) -> str:
    """PRIORITIES を `NUMBER(DATE) | ...` 形式へ整形する。"""
    if priorities_value is None:
        return ""

    pairs: list[str] = []

    def _append_pair(number_value, date_value) -> None:
        n = str(number_value or "").strip()
        d = _normalize_priority_date(date_value)
        if n and d:
            pairs.append(f"{n}({d})")
        elif n:
            pairs.append(n)

    if isinstance(priorities_value, list):
        for item in priorities_value:
            if isinstance(item, dict):
                nums = _to_text_list(item.get("NUMBER") or item.get("number"))
                dates = _to_text_list(item.get("DATE") or item.get("date"))
                if nums and dates:
                    for idx, n in enumerate(nums):
                        d = dates[idx] if idx < len(dates) else dates[-1]
                        _append_pair(n, d)
                else:
                    for n in nums:
                        _append_pair(n, "")
            else:
                for n in _to_text_list(item):
                    _append_pair(n, "")
    elif isinstance(priorities_value, dict):
        nums = _to_text_list(priorities_value.get("NUMBER") or priorities_value.get("number"))
        dates = _to_text_list(priorities_value.get("DATE") or priorities_value.get("date"))
        if nums and dates:
            for idx, n in enumerate(nums):
                d = dates[idx] if idx < len(dates) else dates[-1]
                _append_pair(n, d)
        else:
            for n in nums:
                _append_pair(n, "")

    uniq = list(OrderedDict.fromkeys([p for p in pairs if p]))
    return " | ".join(uniq)


def fetch_priorities_by_guid(guids: list[str], api_key: str) -> dict[str, str]:
    """
    Clarivate Patents Document API（/patents/document/json/）で、
    GUID をキーに PRIORITIES.NUMBER / PRIORITIES.DATE を取得し整形する。
    戻り値: { GUID: "NUMBER(DATE) | NUMBER(DATE)" }
    """
    guids = [str(g).strip() for g in guids if str(g).strip()]
    if not guids:
        return {}
    hdr = _headers(api_key) | {"Accept": "application/json"}
    out: dict[str, str] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = guids[i:i + DOC_BATCH_SIZE]
            bidx = i // DOC_BATCH_SIZE + 1
            bt = (total + DOC_BATCH_SIZE - 1) // DOC_BATCH_SIZE
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "PRIORITIES.NUMBER", "PRIORITIES.DATE"],
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    printp(f"POST DOC priorities batch {bidx}/{bt} try {a}/{attempts} (size={len(chunk)})")
                    r = s.post(DOC_API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
                    r.raise_for_status()
                    try:
                        j = r.json()
                    except ValueError as e:
                        raise RuntimeError(f"DOC priorities: JSON decode failed status={r.status_code} body={r.text[:300]}") from e
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        printp(f"[WARN] DOC priorities: unexpected results type={type(res)}, treating as empty")
                        res = {}

                    for guid_key, rec in res.items():
                        pval = rec.get("PRIORITIES")
                        if pval is None:
                            # API 実装差異でフラットキーになった場合のフォールバック
                            pval = {
                                "NUMBER": rec.get("PRIORITIES.NUMBER"),
                                "DATE": rec.get("PRIORITIES.DATE"),
                            }
                        out[guid_key] = _format_priorities_cell(pval)

                    printp(f"OK  DOC priorities batch {bidx}/{bt}: got {len(res)} records (cum={len(out)})")
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    printp(f"NG  DOC priorities batch {bidx}/{bt} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay)
                        delay *= 2
                except requests.RequestException as e:
                    printp(f"NG  DOC priorities batch {bidx}/{bt} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2
    return out


def _format_titles_cell(titles_value) -> str:
    """TITLES からタイトルを抽出し、先頭1件のみ返す。"""
    if titles_value is None:
        return ""

    texts: list[str] = []

    def _append_texts(value) -> None:
        if value is None:
            return
        if isinstance(value, str):
            s = value.strip()
            if s:
                texts.append(s)
            return
        if isinstance(value, (list, tuple, set)):
            for x in value:
                _append_texts(x)
            return
        if isinstance(value, dict):
            # よく出る構造: {"mat": {"en": "..."}, "docdb": {"en": "..."}, ...}
            preferred = ["TEXT", "text", "en", "ja", "orig", "mat", "docdb"]
            for k in preferred:
                if k in value:
                    _append_texts(value.get(k))
            for k, v in value.items():
                if k not in preferred:
                    _append_texts(v)
            return
        s = str(value).strip()
        if s:
            texts.append(s)

    _append_texts(titles_value)

    uniq = list(OrderedDict.fromkeys([t for t in texts if t]))
    return uniq[0] if uniq else ""


def fetch_titles_by_guid(guids: list[str], api_key: str) -> dict[str, str]:
    """
    Clarivate Patents Document API（/patents/document/json/）で、
    GUID をキーに TITLES.TEXT を取得して整形する。
    戻り値: { GUID: "TITLE" }
    """
    guids = [str(g).strip() for g in guids if str(g).strip()]
    if not guids:
        return {}
    hdr = _headers(api_key) | {"Accept": "application/json"}
    out: dict[str, str] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = guids[i:i + DOC_BATCH_SIZE]
            bidx = i // DOC_BATCH_SIZE + 1
            bt = (total + DOC_BATCH_SIZE - 1) // DOC_BATCH_SIZE
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "TITLES", "TITLES.TEXT"],
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    printp(f"POST DOC titles batch {bidx}/{bt} try {a}/{attempts} (size={len(chunk)})")
                    r = s.post(DOC_API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
                    r.raise_for_status()
                    try:
                        j = r.json()
                    except ValueError as e:
                        raise RuntimeError(f"DOC titles: JSON decode failed status={r.status_code} body={r.text[:300]}") from e
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        printp(f"[WARN] DOC titles: unexpected results type={type(res)}, treating as empty")
                        res = {}

                    for guid_key, rec in res.items():
                        tval = rec.get("TITLES")
                        if tval is None:
                            tval = rec.get("TITLES.TEXT")
                        out[guid_key] = _format_titles_cell(tval)

                    printp(f"OK  DOC titles batch {bidx}/{bt}: got {len(res)} records (cum={len(out)})")
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    printp(f"NG  DOC titles batch {bidx}/{bt} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay)
                        delay *= 2
                except requests.RequestException as e:
                    printp(f"NG  DOC titles batch {bidx}/{bt} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2
    return out


def _extract_dwpi_assignee_codes(value) -> list[str]:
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


def fetch_assignee_codes_by_guid(guids: list[str], api_key: str) -> dict[str, list[str]]:
    """Document API から GUID ごとに DWPI_ASSIGNEES.CODE を取得する。"""
    guids = [str(g).strip() for g in guids if str(g).strip()]
    if not guids:
        return {}
    hdr = _headers(api_key) | {"Accept": "application/json"}
    out: dict[str, list[str]] = {}
    with requests.Session() as s:
        total = len(guids)
        for i in range(0, total, DOC_BATCH_SIZE):
            chunk = guids[i:i + DOC_BATCH_SIZE]
            bidx = i // DOC_BATCH_SIZE + 1
            bt = (total + DOC_BATCH_SIZE - 1) // DOC_BATCH_SIZE
            payload = {
                "GUIDS": chunk,
                "FIELDS": ["GUID", "DWPI_ASSIGNEES"],
            }
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    printp(f"POST DOC assignee-codes batch {bidx}/{bt} try {a}/{attempts} (size={len(chunk)})")
                    r = s.post(DOC_API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
                    r.raise_for_status()
                    j = r.json()
                    res = j.get("results", {}) or {}
                    if not isinstance(res, dict):
                        printp(f"[WARN] DOC assignee-codes: unexpected results type={type(res)}, treating as empty")
                        res = {}
                    for guid_key, rec in res.items():
                        if not isinstance(rec, dict):
                            rec = {}
                        out[str(guid_key)] = _extract_dwpi_assignee_codes(rec.get("DWPI_ASSIGNEES"))
                    printp(f"OK  DOC assignee-codes batch {bidx}/{bt}: got {len(res)} records (cum={len(out)})")
                    break
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    printp(f"NG  DOC assignee-codes batch {bidx}/{bt} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay)
                        delay *= 2
                except requests.RequestException as e:
                    printp(f"NG  DOC assignee-codes batch {bidx}/{bt} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay)
                    delay *= 2
    return out


# ========== HTTP / API 呼び出し ==========
def _headers(api_key: str) -> dict:
    return {
        "X-ApiKey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

def _post(session: requests.Session, payload: dict, api_key: str) -> dict:
    # ★ 圧縮 & keep-alive を明示（大きい応答の転送短縮に効く）
    hdr = _headers(api_key) | {"Accept-Encoding": "gzip, deflate", "Connection": "keep-alive"}
    r = session.post(API_URL, headers=hdr, json=payload, timeout=TIMEOUT)
    r.raise_for_status()
    printp(f"HTTP OK bytes={len(r.content)}")
    try:
        return r.json()
    except ValueError as e:
        raise RuntimeError(f"JSON decode error: status={r.status_code} body={r.text[:300]}") from e

def _sql_eq_payload(field: str, value: str, fields: list[str], limit: int = 1000, offset: int = 0) -> dict:
    return {
        "QUERY": {
            "ALG": "SQL",
            "FIELD": field,
            "OP": "EQ",
            "VALUE": str(value).strip(),
        },
        "FIELDS": fields,
        "LIMIT": limit,
        "OFFSET": offset,
    }

def _sql_in_payload(field: str, values: list[str], fields: list[str], limit: int = 1000, offset: int = 0) -> dict:
    return {
        "QUERY": {
            "ALG": "SQL",
            "FIELD": field,
            "OP": "IN",
            "VALUE": [str(v).strip() for v in values if str(v).strip()],
        },
        "FIELDS": fields,
        "LIMIT": limit,
        "OFFSET": offset,
    }

def _sql_in_payload_str(field: str, values: list[str], fields: list[str], limit: int = 1000, offset: int = 0) -> dict:
    return {
        "QUERY": {
            "ALG": "SQL",
            "FIELD": field,
            "OP": "IN",
            "VALUE": ",".join([str(v).strip() for v in values if str(v).strip()]),
        },
        "FIELDS": fields,
        "LIMIT": limit,
        "OFFSET": offset,
    }

def fetch_by_in(field: str, values: list[str], fields: list[str], api_key: str) -> list[dict]:
    values = [
        re.sub(r"_+$", "",                       # 末尾の '_' を除去
        re.sub(r"[^\x20-\x7E]", "", str(v))      # 制御文字除去
        ).strip().upper()                        # 空白除去＋大文字化
        for v in values
        if str(v).strip()
    ]

    if not values:
        return []

    out: list[dict] = []

    with requests.Session() as s:
        page_limit = 1000

        # 共通：進捗ログ＋軽量リトライ
        def _post_with_retry(payload_builder, mode_label: str, _field: str, _chunk, _fields, _limit: int, _offset: int):
            attempts, delay = 3, 1.0
            for a in range(1, attempts + 1):
                try:
                    size = len(_chunk) if isinstance(_chunk, (list, tuple)) else 1
                    printp(f"POST {_field} {mode_label}: size={size} try {a}/{attempts}")
                    j = _post(s, payload_builder(_field, _chunk, _fields, _limit, _offset), api_key)
                    docs = j.get("result", [])
                    printp(f"OK  {_field} {mode_label}: got {len(docs)} docs (cum={len(out)+len(docs)})")
                    return docs
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    retriable = status in (408, 429, 500, 502, 503, 504)
                    printp(f"NG  {_field} {mode_label} HTTP {status or ''}: {e}")
                    if not retriable or a == attempts:  # 4xxなどは即終了
                        raise
                    if status == 429:
                        ra = (getattr(e.response, "headers", None) or {}).get("Retry-After")
                        wait = float(ra) if ra and str(ra).replace(".", "", 1).isdigit() else delay
                        time.sleep(wait)
                        delay *= 2
                    else:
                        time.sleep(delay); delay *= 2
                except requests.RequestException as e:
                    printp(f"NG  {_field} {mode_label} req error: {e}")
                    if a == attempts:
                        raise
                    time.sleep(delay); delay *= 2

        def _fetch_with_paging(payload_builder, mode_label: str, _field: str, _chunk, _fields):
            got: list[dict] = []
            offset = 0
            page = 1
            while True:
                docs = _post_with_retry(
                    payload_builder,
                    f"{mode_label} page {page}",
                    _field,
                    _chunk,
                    _fields,
                    page_limit,
                    offset,
                )
                if not isinstance(docs, list):
                    break
                got.extend(docs)
                if len(docs) < page_limit:
                    break
                offset += page_limit
                page += 1
            return got

        # ★★ DWPI専用パス：単一・数字のみ → EQ。その他（1件英字含む／2件以上）→ 文字列IN ★★
        if field == "DWPI_ACCESSION_NUMBER":
            if len(values) == 1 and values[0].isdigit():
                v = values[0]
                try:
                    docs = _fetch_with_paging(
                        lambda f, one, fs, l, o: _sql_eq_payload(f, one, fs, l, o),
                        f"EQ(numeric:{v})", field, v, fields
                    )
                    out.extend(docs)
                except Exception as e:
                    printp(f"ERR {field} EQ(numeric:{v}): giving up due to {e}")
                return out  # 早期return

            # 1件（英字含む）も 2件以上も、最初から IN(string) を使う（arrayは使わない）
            total = len(values)
            for i in range(0, total, BATCH_SIZE):
                chunk = values[i : i + BATCH_SIZE]
                bidx = i // BATCH_SIZE + 1
                bt   = (total + BATCH_SIZE - 1) // BATCH_SIZE
                docs = _fetch_with_paging(
                    lambda f, ch, fs, l, o: _sql_in_payload_str(f, ch, fs, l, o),
                    f"IN(string) batch {bidx}/{bt}", field, chunk, fields
                )
                out.extend(docs)
            return out  # ここで終了
            
        # ★★ PUBLICATION_NUMBER も最初から IN(string) が安定 ★★
        if field == "PUBLICATION_NUMBER":
            total = len(values)
            for i in range(0, total, BATCH_SIZE):
                chunk = values[i : i + BATCH_SIZE]
                bidx = i // BATCH_SIZE + 1
                bt   = (total + BATCH_SIZE - 1) // BATCH_SIZE
                docs = _fetch_with_paging(
                    lambda f, ch, fs, l, o: _sql_in_payload_str(f, ch, fs, l, o),
                    f"IN(string) batch {bidx}/{bt}", field, chunk, fields
                )
                out.extend(docs)
            return out


        # ★ それ以外のフィールドは従来どおり
        total = len(values)
        for i in range(0, total, BATCH_SIZE):
            chunk = values[i : i + BATCH_SIZE]
            bidx = i // BATCH_SIZE + 1
            bt   = (total + BATCH_SIZE - 1) // BATCH_SIZE
            try:
                docs = _fetch_with_paging(
                    lambda f, ch, fs, l, o: _sql_in_payload(f, ch, fs, l, o),
                    f"IN(array) batch {bidx}/{bt}", field, chunk, fields
                )
            except requests.HTTPError as e:
                status = getattr(e.response, "status_code", None)
                if status in (408, 429, 500, 502, 503, 504):
                    raise  # 形式エラーではなく再試行/上位委譲が必要なエラー
                printp(f"INFO {field} batch {bidx}: array failed → fallback to string")
                docs = _fetch_with_paging(
                    lambda f, ch, fs, l, o: _sql_in_payload_str(f, ch, fs, l, o),
                    f"IN(string) batch {bidx}/{bt}", field, chunk, fields
                )
            out.extend(docs)

    return out


def fetch_by_in_tolerant(field: str, values: list[str], fields: list[str], api_key: str, split_size: int = 80) -> tuple[list[dict], list[str]]:
    """
    fetch_by_in() の 400 を値単位で隔離して、処理を継続する。
    戻り値: (docs, bad_values)
    """
    cleaned = [str(v).strip() for v in values if str(v).strip()]
    if not cleaned:
        return [], []

    docs: list[dict] = []
    bad_values: list[str] = []

    def _fetch_chunk(chunk: list[str]) -> None:
        if not chunk:
            return
        try:
            docs.extend(fetch_by_in(field, chunk, fields, api_key))
            return
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if status != 400:
                raise

            if len(chunk) == 1:
                bad_values.append(chunk[0])
                printp(f"WARN {field}: skip bad value due to HTTP 400 -> {chunk[0]}")
                return

            mid = len(chunk) // 2
            _fetch_chunk(chunk[:mid])
            _fetch_chunk(chunk[mid:])

    # 再帰深さを抑えるため、先に固定サイズへ分割してから隔離処理
    for i in range(0, len(cleaned), max(1, int(split_size))):
        _fetch_chunk(cleaned[i:i + max(1, int(split_size))])

    bad_values = list(OrderedDict.fromkeys(bad_values))
    return docs, bad_values


# ========== 同一レコードの集約 ==========
def _record_key(doc: dict) -> tuple:
    """同一公開レコードを識別するためのキー。必要に応じて調整可。"""
    guid = str(doc.get("GUID", "") or "").strip()
    if guid:
        # GUID がある場合は最優先で同一性を判定する。
        return ("GUID", guid)
    pub = str(doc.get("PUBLICATION_NUMBER", "") or "").strip().upper()
    app = str(doc.get("APPLICATION_NUMBER", "") or "").strip().upper()
    if pub:
        return ("PUB", pub, app)
    return (
        str(doc.get("DWPI_ACCESSION_NUMBER", "") or "").strip(),
        pub,
        app,
    )

def aggregate_docs(docs: list[dict]) -> list[dict]:
    buckets: dict[tuple, dict] = {}
    scalar_fields = [
        "DWPI_ACCESSION_NUMBER",
        "PUBLICATION_NUMBER",
        "APPLICATION_NUMBER",
        "DEAD_ALIVE_STATUS",
        "APPLICATION_DATE",
        "PUBLICATION_DATE",
        "DWPI_TITLE",
        "DSI_STRENGTH_INDEX",
        "GUID",
    ]
    for d in docs:
        k = _record_key(d)
        if k not in buckets:
            # ここでは "来ているものだけ" を初期化
            base = {
                "DWPI_ACCESSION_NUMBER": d.get("DWPI_ACCESSION_NUMBER"),
                "PUBLICATION_NUMBER": d.get("PUBLICATION_NUMBER"),
                "APPLICATION_NUMBER": d.get("APPLICATION_NUMBER"),
                "DEAD_ALIVE_STATUS": d.get("DEAD_ALIVE_STATUS"),
                "APPLICATION_DATE": d.get("APPLICATION_DATE"),
                "PUBLICATION_DATE": d.get("PUBLICATION_DATE"),
                "DWPI_TITLE": d.get("DWPI_TITLE"),
                "DSI_STRENGTH_INDEX": d.get("DSI_STRENGTH_INDEX"),
                "GUID": d.get("GUID"),
            }
            buckets[k] = {k0: v0 for k0, v0 in base.items() if v0 is not None}
            # 収集スロット（存在したら詰める）
            buckets[k]["_cpc_list"] = []
            buckets[k]["_fi_list"] = []
            buckets[k]["_assignee_list"] = []
            buckets[k]["_assignee_code_list"] = []
            buckets[k]["_inventor_list"] = []
            buckets[k]["_grant_list"] = []

        # 先に入った行が空値で後続行に実値がある場合は補完する
        for sf in scalar_fields:
            cur = buckets[k].get(sf)
            if cur is None or str(cur).strip() == "":
                newv = d.get(sf)
                if newv is not None and str(newv).strip() != "":
                    buckets[k][sf] = newv

        # 以降は "あれば詰める"
        if "CPC_CURRENT" in d and d.get("CPC_CURRENT"):
            v = d.get("CPC_CURRENT")
            buckets[k]["_cpc_list"].extend(v if isinstance(v, (list, tuple, set)) else [v])

        if "JP_CLASS_FI_CODE" in d and d.get("JP_CLASS_FI_CODE"):
            v = d.get("JP_CLASS_FI_CODE")
            buckets[k]["_fi_list"].extend(v if isinstance(v, (list, tuple, set)) else [v])

        if "ASSIGNEE_NAME" in d and d.get("ASSIGNEE_NAME"):
            v = d.get("ASSIGNEE_NAME")
            buckets[k]["_assignee_list"].extend(_split_assignee_items(v) if isinstance(v, str) else
                                                sum((_split_assignee_items(x) for x in v), []))

        if "DWPI_ASSIGNEE_CODE" in d and d.get("DWPI_ASSIGNEE_CODE"):
            v = d.get("DWPI_ASSIGNEE_CODE")
            buckets[k]["_assignee_code_list"].extend(_split_code_items(v) if isinstance(v, str) else
                                                     sum((_split_code_items(x) for x in v), []))

        if "INVENTOR_NAME" in d and d.get("INVENTOR_NAME"):
            v = d.get("INVENTOR_NAME")
            buckets[k]["_inventor_list"].extend(_split_inventor_items(v) if isinstance(v, str) else
                                                sum((_split_inventor_items(x) for x in v), []))

        if "GRANT_DATE" in d and d.get("GRANT_DATE"):
            v = d.get("GRANT_DATE")
            if isinstance(v, (list, tuple, set)):
                buckets[k]["_grant_list"].extend([str(x).strip() for x in v if str(x).strip()])
            elif isinstance(v, str):
                buckets[k]["_grant_list"].extend(_split_candidates(v))
            else:
                buckets[k]["_grant_list"].append(str(v).strip())

    out = []
    for _, row in buckets.items():
        # 正規化は "スロットが非空なら" 実行
        if row["_cpc_list"]:
            row["CPC_CURRENT"] = normalize_cpc_cell(row["_cpc_list"])
        if row["_fi_list"]:
            row["JP_CLASS_FI_CODE"] = normalize_fi_cell(row["_fi_list"])
        row["_GRANT_DATE_CANDIDATES"] = row["_grant_list"]
        row["_ASSIGNEE_CANDIDATES"] = row["_assignee_list"]
        row["_ASSIGNEE_CODE_CANDIDATES"] = row["_assignee_code_list"]
        row["_INVENTOR_CANDIDATES"] = row["_inventor_list"]

        # 使い終えたスロットは削除
        for ktmp in ["_cpc_list","_fi_list","_grant_list","_assignee_list","_assignee_code_list","_inventor_list"]:
            row.pop(ktmp, None)

        # None → "" の最低限
        for k2, v2 in list(row.items()):
            if v2 is None:
                row[k2] = ""
        out.append(row)
    return out


# --- 追加：HEAVY ドキュメントの後追いマージ ---
def merge_heavy_fields(merged_docs: list[dict], heavy_docs: list[dict]) -> None:
    """PUBLICATION_NUMBER をキーに、HEAVY フィールドを merged_docs へ追記/上書きする。"""
    heavy_map: dict[str, list[dict]] = {}
    for hd in heavy_docs:
        pn = str(hd.get("PUBLICATION_NUMBER","")).strip()
        if pn: heavy_map.setdefault(pn, []).append(hd)
    for d in merged_docs:
        pn = str(d.get("PUBLICATION_NUMBER","")).strip()
        if not pn or pn not in heavy_map: continue
        for hd in heavy_map[pn]:
            if hd.get("DWPI_TITLE"): d["DWPI_TITLE"] = hd["DWPI_TITLE"]
            if "CPC_CURRENT" in hd and hd.get("CPC_CURRENT"):
                v = hd["CPC_CURRENT"]; buf = d.get("_cpc_list", [])
                buf.extend(v if isinstance(v,(list,tuple,set)) else [v]); d["_cpc_list"] = buf
            if "JP_CLASS_FI_CODE" in hd and hd.get("JP_CLASS_FI_CODE"):
                v = hd["JP_CLASS_FI_CODE"]; buf = d.get("_fi_list", [])
                buf.extend(v if isinstance(v,(list,tuple,set)) else [v]); d["_fi_list"] = buf
            if "ASSIGNEE_NAME" in hd and hd.get("ASSIGNEE_NAME"):
                buf = d.get("_ASSIGNEE_CANDIDATES", [])
                if isinstance(hd["ASSIGNEE_NAME"], str):
                    buf.extend(_split_assignee_items(hd["ASSIGNEE_NAME"]))
                else:
                    for x in hd["ASSIGNEE_NAME"]: buf.extend(_split_assignee_items(x))
                d["_ASSIGNEE_CANDIDATES"] = buf
            if "DWPI_ASSIGNEE_CODE" in hd and hd.get("DWPI_ASSIGNEE_CODE"):
                buf = d.get("_ASSIGNEE_CODE_CANDIDATES", [])
                if isinstance(hd["DWPI_ASSIGNEE_CODE"], str):
                    buf.extend(_split_code_items(hd["DWPI_ASSIGNEE_CODE"]))
                else:
                    for x in hd["DWPI_ASSIGNEE_CODE"]: buf.extend(_split_code_items(x))
                d["_ASSIGNEE_CODE_CANDIDATES"] = buf
            if "INVENTOR_NAME" in hd and hd.get("INVENTOR_NAME"):
                buf = d.get("_INVENTOR_CANDIDATES", [])
                if isinstance(hd["INVENTOR_NAME"], str):
                    buf.extend(_split_inventor_items(hd["INVENTOR_NAME"]))
                else:
                    for x in hd["INVENTOR_NAME"]: buf.extend(_split_inventor_items(x))
                d["_INVENTOR_CANDIDATES"] = buf
    # CPC/FI はここで再正規化（他は build_output_rows で最終化）
    for d in merged_docs:
        if d.get("_cpc_list"):
            d["CPC_CURRENT"] = normalize_cpc_cell(d.pop("_cpc_list"))
        if d.get("_fi_list"):
            d["JP_CLASS_FI_CODE"] = normalize_fi_cell(d.pop("_fi_list"))


# ========== 登録日（GRANT_DATE）ユーティリティ ==========
def _parse_date_yyyymmdd_any(s: str):
    """
    'YYYYMMDD' または 'YYYY-MM-DD' 等から日付を抽出し、datetime.date を返す。
    数字以外は除去して先頭8桁を YYYY MM DD として解釈。
    失敗時は None。
    """
    if not s:
        return None
    digits = re.sub(r"\D", "", s)
    if len(digits) < 8:
        return None
    y, m, d = int(digits[:4]), int(digits[4:6]), int(digits[6:8])
    try:
        return datetime(y, m, d).date()
    except Exception:
        return None

def collect_grant_dates(value):
    """
    GRANT_DATE の原値（文字列/配列/その他）から、
    - ' | ' で結合した全登録日（重複排除・昇順）
    - 最も古い登録日
    を返す。
    戻り値: (joined_all, oldest)
    """
    # まず候補を配列に展開
    if value is None:
        candidates = []
    elif isinstance(value, (list, tuple, set)):
        candidates = [str(v).strip() for v in value if str(v).strip()]
    elif isinstance(value, str):
        candidates = _split_candidates(value)  # 既存の区切り正規化を流用
    else:
        candidates = [str(value).strip()]

    parsed = []
    for c in candidates:
        dt = _parse_date_yyyymmdd_any(c)
        if dt:
            parsed.append((dt, c))

    # 日付の昇順でソート
    parsed.sort(key=lambda x: x[0])

    # 同一日付（同一YYYY-MM-DD）を重複排除
    uniq = []
    seen = set()
    for dt, orig in parsed:
        key = dt.isoformat()
        if key not in seen:
            seen.add(key)
            # 表示は元の文字列を優先（YYYYMMDDのまま/ハイフン付きなど、そのまま）
            uniq.append((dt, orig))

    joined_all = " | ".join(orig for _, orig in uniq)
    oldest = uniq[0][1] if uniq else ""

    return joined_all, oldest


# ========== 2段階目：APPLICATION_NUMBER → (PUBLICATION_NUMBER, PATENT_TYPE) ==========
def build_appnum_to_pub_map(app_numbers: list[str], api_key: str) -> dict[str, dict[str, list[str]]]:
    """
    APPLICATION_NUMBER をキーに、再検索で得た PUBLICATION_NUMBER を
    PATENT_TYPE に応じて振り分ける。
    戻り値: { app_num: {"公開番号": [...], "登録番号": [...]} }
    """
    needed_fields = ["APPLICATION_NUMBER", "PUBLICATION_NUMBER", "PATENT_TYPE"]
    docs = fetch_by_in("APPLICATION_NUMBER", app_numbers, needed_fields, api_key)

    app_map: dict[str, dict[str, list[str]]] = {}
    for d in docs:
        app = str(d.get("APPLICATION_NUMBER", "")).strip()
        pub = str(d.get("PUBLICATION_NUMBER", "")).strip()
        ptype = str(d.get("PATENT_TYPE", "")).strip().upper()
        if not app or not pub:
            continue
        entry = app_map.setdefault(app, {"公開番号": [], "登録番号": []})
        if ptype == "A":
            entry["公開番号"].append(pub)
        elif ptype in ("G", "U"):
            entry["登録番号"].append(pub)
        # それ以外のタイプは無視
    return app_map

def _clean_pubnum(pn: str) -> str:
    """公開番号の末尾に付いている '_' を除去し、前後空白もトリム"""
    return re.sub(r'_+$', '', str(pn).strip())

def build_acc_to_dwpi_family_map(
    accessions: list[str],
    api_key: str,
    family_countries: list[str] | None = None,
) -> dict[str, dict]:
    needed = ["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER", "PUBLICATION_DATE", "DEAD_ALIVE_STATUS"]
    printp(f"Start DWPI family fetch: {len(accessions)} accessions")
    docs, bad_accessions = fetch_by_in_tolerant("DWPI_ACCESSION_NUMBER", accessions, needed, api_key)
    printp(f"DWPI family raw docs: {len(docs)}")
    if bad_accessions:
        printp(f"WARN DWPI family: skipped {len(bad_accessions)} bad accession(s) due to HTTP 400")

    tmp: dict[str, list[tuple]] = {}
    for idx, d in enumerate(docs, 1):
        acc = str(d.get("DWPI_ACCESSION_NUMBER", "")).strip()
        pn  = _clean_pubnum(d.get("DWPI_PUBLICATION_NUMBER", ""))
        pd  = str(d.get("PUBLICATION_DATE", "")).strip()
        stc = str(d.get("DEAD_ALIVE_STATUS", "")).strip()  # 'A','D','I', etc.
        dt  = _parse_date_yyyymmdd_any(pd)
        if not acc or not pn:
            continue
        tmp.setdefault(acc, []).append((dt, pn, stc))
        if VERBOSE and (idx % 1000 == 0):
            printp(f"  parsed {idx} docs... unique acc so far={len(tmp)}")

    selected = [str(c).strip().upper() for c in (family_countries or ["JP", "US", "EP", "CN", "KR"]) if str(c).strip()]
    five = set(OrderedDict.fromkeys(selected))
    fam_map: dict[str, dict] = {}

    for j, (acc, arr) in enumerate(tmp.items(), 1):
        # 公開日昇順（欠損日は末尾）
        arr.sort(key=lambda x: (x[0] is None, x[0]))

        joined_list: list[str] = []
        five_alive: list[str]  = []
        five_dead: list[str]   = []
        others: list[str]      = []

        # 順序を保った重複排除のための集合
        seen_joined = set()
        seen_alive  = set()
        seen_dead   = set()
        seen_others = set()

        for dt, pn, stc in arr:
            # メインの joined
            if pn not in seen_joined:
                seen_joined.add(pn)
                joined_list.append(pn)

            cc = pn[:2] if len(pn) >= 2 else ""
            if cc in five:
                s_jp = map_status(stc)  # '有効' / '失効' / ''
                if s_jp == "有効":
                    if pn not in seen_alive:
                        seen_alive.add(pn)
                        five_alive.append(pn)
                elif s_jp == "失効":
                    if pn not in seen_dead:
                        seen_dead.add(pn)
                        five_dead.append(pn)
                # ステータス不明なら何もしない（五庁だが有効/失効不明）
            else:
                if pn not in seen_others:
                    seen_others.add(pn)
                    others.append(pn)

        fam_map[acc] = {
            "joined": " | ".join(joined_list),
            "five_alive": " | ".join(five_alive),
            "five_dead":  " | ".join(five_dead),
            "others":     " | ".join(others),
        }

        if VERBOSE and (j % 100 == 0):
            printp(f"  built {j}/{len(tmp)} acc families")

    printp(f"DWPI family built: {len(fam_map)} / requested {len(accessions)}")
    return fam_map


# ========== 出力行の構築 ==========
def build_output_rows(merged_docs: list[dict],
                      app_map: dict[str, dict[str, list[str]]],
                      fam_map: dict[str, dict]) -> list[dict]:
    rows: list[dict] = []
    for d in merged_docs:
        app = str(d.get("APPLICATION_NUMBER", "")).strip()
        pub = str(d.get("PUBLICATION_NUMBER", "")).strip()
        acc = str(d.get("DWPI_ACCESSION_NUMBER", "")).strip()

        pub_group = app_map.get(app, {"公開番号": [], "登録番号": []})
        koukai_list = list(OrderedDict.fromkeys(pub_group.get("公開番号", [])))
        touroku_list = list(OrderedDict.fromkeys(pub_group.get("登録番号", [])))

        status_jp = map_status(d.get("DEAD_ALIVE_STATUS", ""))
        country = pub[:2] if len(pub) >= 2 else ""
        fi_str = normalize_cell("JP_CLASS_FI_CODE", d.get("JP_CLASS_FI_CODE"))
        cpc_str = normalize_cell("CPC_CURRENT", d.get("CPC_CURRENT"))
        tokkyo_bunrui = fi_str if country == "JP" else cpc_str

        _, grant_oldest = collect_grant_dates(d.get("_GRANT_DATE_CANDIDATES"))

        # ★ fam_map から4種を取得
        fam_info = fam_map.get(acc, {}) or {}
        dwpi_joined   = fam_info.get("joined", "")
        five_alive    = fam_info.get("five_alive", "")
        five_dead     = fam_info.get("five_dead", "")
        others_family = fam_info.get("others", "")
        assignee_joined = normalize_assignee_cell(d.get("_ASSIGNEE_CANDIDATES", []))
        assignee_code_joined = normalize_assignee_code_cell(d.get("_ASSIGNEE_CODE_CANDIDATES", []))
        inventor_joined = normalize_inventor_cell(d.get("_INVENTOR_CANDIDATES", []))

        row = {
            "国コード": country,
            "ファミリ番号": acc,
            "公報番号": pub,
            "公開日": d.get("PUBLICATION_DATE", ""),
            "ステータス": status_jp,
            "出願人/権利者": assignee_joined, # d.get("ASSIGNEE_NAME", ""),
            "タイトル": d.get("_TITLE", ""),
            "出願人コード": assignee_code_joined, # " | ".join(OrderedDict.fromkeys(d.get("_ASSIGNEE_CODE_CANDIDATES", []))),
            "発明者": inventor_joined,
            "DWPIタイトル": d.get("DWPI_TITLE", ""),
            "公開番号": " | ".join(koukai_list),
            "登録番号": " | ".join(touroku_list),
            "登録日": grant_oldest,
            "出願日": d.get("APPLICATION_DATE", ""),
            "出願番号": app,
            "優先権情報": d.get("_PRIORITIES", ""),
            "特許分類": tokkyo_bunrui,
            "DWPIファミリ": dwpi_joined,           # 既存列
            "五庁有効ファミリ": five_alive,                 # ★ 追加
            "五庁失効ファミリ": five_dead,                  # ★ 追加
            "その他ファミリ": others_family,                # ★ 追加
            "DSI index": d.get("DSI_STRENGTH_INDEX", ""),
        }      
        
        # ★ OUTPUT_FIELDS は日本語列名なので、そのまま詰める（条件分岐は不要）
        row["請求項1"]     = d.get("_FIRST_CLAIM", "")
        row["独立請求項"]       = d.get("_INDEPENDENT_CLAIMS", "")
        row["全請求項"]         = d.get("_CLAIMS", "")
        row["抄録"] = d.get("_AUTHOR_ABSTRACT", "")
        row["DWPI抄録（新規性）"] = d.get("_ABST_NOVELTY", "")
        row["DWPI抄録（優位性）"] = d.get("_ABST_ADVANTAGE", "")
        row["DWPI抄録（用途）"]   = d.get("_ABST_USE", "")

        # # 任意：出力列に存在する場合のみクレーム3列を追加（後方互換）
        # if "CLAIMS" in OUTPUT_FIELDS:
        #     row["全請求項"] = d.get("_CLAIMS", "")
        # if "INDEPENDENT_CLAIMS" in OUTPUT_FIELDS:
        #     row["独立請求項"] = d.get("_INDEPENDENT_CLAIMS", "")
        # if "FIRST_CLAIM" in OUTPUT_FIELDS:
        #     row["最初の請求項"] = d.get("_FIRST_CLAIM", "")
        # # 任意：出力列に存在する場合のみ DWPI_ABSTRACT 3列を追加（後方互換）
        # if "DWPI_ABSTRACT.NOVELTY" in OUTPUT_FIELDS:
        #     row["DWPI抄録（新規性）"] = d.get("_ABST_NOVELTY", "")
        # if "DWPI_ABSTRACT.ADVANTAGE" in OUTPUT_FIELDS:
        #     row["DWPI抄録（優位性）"] = d.get("_ABST_ADVANTAGE", "")
        # if "DWPI_ABSTRACT.USE" in OUTPUT_FIELDS:
        #     row["DWPI抄録（用途）"] = d.get("_ABST_USE", "")

        for k, v in row.items():
            if v is None:
                row[k] = ""
        rows.append(row)
    return rows

# ========== CSV 書き出し ==========
def write_csv(rows: list[dict], fields=OUTPUT_FIELDS, path="result.csv"):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    print(f"[INFO] CSV written: {path} (rows={len(rows)})")

# ========== メイン ==========
def main():
    api_key = os.environ.get(API_KEY_ENV, "")
    if not api_key:
        print(f"ERROR: 環境変数 {API_KEY_ENV} が設定されていません。環境変数にセットしてください。", file=sys.stderr)
        sys.exit(1)

    # 1) 公開番号で最初の検索
    initial_pub_numbers = [
        "US20130215948A1",
        "JP2010157215A",
        "JP2005135453A",
        "JP04723178B2", 
        "CN110831930B",
        "CN114206847B",
        "CN114949229A",
        "CN110831930B","CN114206847B","CN114949229A","CN115487297A","CN115612563A",
        "CN116440156A","CN117120048A","CN117561083A","CN117580477A","CN118215503A",
        "CN118453493A","CN118475346A","CN118649180A","CN118812481A","CN119997937A",
        "JP07175431B1","JP07248836B2","JP07273235B2","JP07320113B2","JP07589393B2",
        "JP2023011735A","JP2023099107A","JP2023110041A","JP2023153926A","JP2023514396A",
        "JP2023550838A","JP2024097963A","JP2024147549A","JP2024152702A","JP2024152703A",
        "JP2024505517A","JP2024533395A","JP2024539198A","JP2025024083A","JP2025502601A",
        "US7910751B2","US8507688B2","US10208010B2","US10350232B1","US10940132B2",
        "US10973913B2","US11931412B2","US12286414B2","US20220023213A1","US20220031739A1",
        "US20220079928A1","US20220370404A1","US20230037121A1","US20230105693A1",
        "US20230140895A1","US20240050512A1","US20240180827A1","US20240270675A1",
        "US20240408083A1","US20250032500A1","US20250064725A1",
        "US20250120918A1",
        "US20250134808A1","US20250134854A1","US20250161500A1","WO2023208882A1","WO2024025497A1",

        "US20140360270A1",
        "US20180335329A1",
        "US20190011299A1",
        "US20190331642A1",
        "US20190368907A1",
        "US20200096372A1",
        "DE102019124457A1",
        "US20210102825A1",
        "DE202021103867U1",
        "DE202020105377U1",
        "US20220187251A1",
        "US20220196601A1",
        "US20250162236A1",
    ]

    # 1) 軽量フィールドのみ取得
    printp("Phase 1: PUBLICATION_NUMBER search (LIGHT) start")
    docs, bad_light = fetch_by_in_tolerant("PUBLICATION_NUMBER", initial_pub_numbers, FIELDS_REQ_LIGHT, api_key)

    bad_light_set = {str(x).strip().upper() for x in bad_light if str(x).strip()}
    found_pub_set = {
        str(d.get("PUBLICATION_NUMBER", "")).strip().upper()
        for d in docs
        if str(d.get("PUBLICATION_NUMBER", "")).strip()
    }
    missing_base = [
        str(pn).strip().upper()
        for pn in initial_pub_numbers
        if str(pn).strip().upper() and str(pn).strip().upper() not in found_pub_set and str(pn).strip().upper() not in bad_light_set
    ]
    missing_base = list(OrderedDict.fromkeys(missing_base))

    if missing_base:
        printp(f"Phase 1: retry base-missing pubs count={len(missing_base)}")
        retry_docs: list[dict] = []
        retry_bad: list[str] = []
        for pn in missing_base:
            one_docs, one_bad = fetch_by_in_tolerant("PUBLICATION_NUMBER", [pn], FIELDS_REQ_LIGHT, api_key)
            if one_docs:
                retry_docs.extend(one_docs)
            if one_bad:
                retry_bad.extend(one_bad)

        if retry_docs:
            docs.extend(retry_docs)

        if retry_bad:
            bad_light_set.update(str(x).strip().upper() for x in retry_bad if str(x).strip())

        found_pub_set_after = {
            str(d.get("PUBLICATION_NUMBER", "")).strip().upper()
            for d in docs
            if str(d.get("PUBLICATION_NUMBER", "")).strip()
        }
        still_missing = [pn for pn in missing_base if pn not in found_pub_set_after]
        if still_missing:
            printp(
                f"WARN Phase 1: still missing base docs after retry count={len(still_missing)} sample={still_missing[:20]}"
            )

    bad_light = list(OrderedDict.fromkeys(list(bad_light) + [x for x in bad_light_set if x]))
    if bad_light:
        printp(f"WARN Phase 1: skipped due to HTTP 400 count={len(bad_light)} sample={bad_light[:20]}")
    printp(f"Phase 1 done: docs={len(docs)}")


    # 2) 同一公開レコードの集約（CPC/FI の結合等）
    printp("Phase 2: aggregate start")
    merged_docs = aggregate_docs(docs) # ★ 重複呼び出しをここに一本化
    printp(f"Phase 2 done: merged={len(merged_docs)}")
    
    
    # 3) HEAVY フィールドを対象 pub に限定して後追い取得 → マージ
    pubs = [str(d.get("PUBLICATION_NUMBER","")).strip() for d in merged_docs if str(d.get("PUBLICATION_NUMBER","")).strip()]
    pubs = list(OrderedDict.fromkeys(pubs))
    if pubs:
        printp(f"Phase 3: fetch HEAVY fields for {len(pubs)} pubs")
        heavy_docs = fetch_by_in("PUBLICATION_NUMBER", pubs, FIELDS_REQ_HEAVY, api_key)
        printp(f"Phase 3 done: heavy_docs={len(heavy_docs)}")
        merge_heavy_fields(merged_docs, heavy_docs)
        if heavy_docs:
            sample_keys = sorted(list(heavy_docs[0].keys()))
            printp(f"Phase 3: sample heavy keys[0]={sample_keys}")

    # 4) GUID をキーにクレーム（CLAIMS / INDEPENDENT_CLAIMS / FIRST_CLAIM）を取得
    guids = [str(d.get("GUID","")).strip() for d in merged_docs if str(d.get("GUID","")).strip()]
    guids = list(OrderedDict.fromkeys(guids))
    if guids:
        printp(f"Phase 4: fetch CLAIMS for {len(guids)} GUIDs")
        claims_map = fetch_claims_by_guid(guids, api_key)
        printp(f"Phase 4 done: claims_map size={len(claims_map)}")
        for d in merged_docs:
            g = str(d.get("GUID","")).strip()
            if not g:
                continue
            rec = claims_map.get(g)
            # if rec:
                # 出力列に含めるかは build_output_rows 側で制御
                # d["_CLAIMS"] = rec.get("CLAIMS","")
                # d["_INDEPENDENT_CLAIMS"] = rec.get("INDEPENDENT_CLAIMS","")
                # d["_FIRST_CLAIM"] = rec.get("FIRST_CLAIM","")
            if rec:
                raw_claims = rec.get("CLAIMS","")
                # 👇ここに入れる（デバッグ）
                # print("=== RAW CLAIMS ===")
                # print(raw_claims[:5000])
                d["_CLAIMS"] = normalize_claim_text(rec.get("CLAIMS",""))
                d["_INDEPENDENT_CLAIMS"] = normalize_claim_text(rec.get("INDEPENDENT_CLAIMS",""))
                d["_FIRST_CLAIM"] = normalize_claim_text(rec.get("FIRST_CLAIM",""))               


    # 5) GUID をキーに DWPI_ABSTRACT（NOVELTY/ADVANTAGE/USE）を取得
    if guids:
        printp(f"Phase 5: fetch DWPI_ABSTRACT for {len(guids)} GUIDs")
        abstract_map = fetch_abstracts_by_guid(guids, api_key)
        printp(f"Phase 5 done: abstract_map size={len(abstract_map)}")
        for d in merged_docs:
            g = str(d.get("GUID","")).strip()
            if not g:
                continue
            rec = abstract_map.get(g)
            if rec:
                d["_ABST_NOVELTY"]   = rec.get("NOVELTY","")
                d["_ABST_ADVANTAGE"] = rec.get("ADVANTAGE","")
                d["_ABST_USE"]       = rec.get("USE","")

    # 6) GUID をキーに PRIORITIES（NUMBER/DATE）を取得
    if guids:
        printp(f"Phase 6: fetch PRIORITIES for {len(guids)} GUIDs")
        priorities_map = fetch_priorities_by_guid(guids, api_key)
        printp(f"Phase 6 done: priorities_map size={len(priorities_map)}")
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            d["_PRIORITIES"] = priorities_map.get(g, "")

    # 7) GUID をキーに TITLES.TEXT を取得
    if guids:
        printp(f"Phase 7: fetch TITLES for {len(guids)} GUIDs")
        titles_map = fetch_titles_by_guid(guids, api_key)
        printp(f"Phase 7 done: titles_map size={len(titles_map)}")
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            d["_TITLE"] = titles_map.get(g, "")

    # 8) GUID をキーに DWPI_ASSIGNEES.CODE を取得（出願人コードを上書き）
    if guids:
        printp(f"Phase 8: fetch DWPI_ASSIGNEES.CODE for {len(guids)} GUIDs")
        assignee_code_map = fetch_assignee_codes_by_guid(guids, api_key)
        printp(f"Phase 8 done: assignee_code_map size={len(assignee_code_map)}")
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            if not g:
                continue
            # 出願人コードは Document API（DWPI_ASSIGNEES.CODE）を最終採用
            d["_ASSIGNEE_CODE_CANDIDATES"] = assignee_code_map.get(g, [])


    # 9) APPLICATION_NUMBER をキーに再検索（PUBLICATION_NUMBER, PATENT_TYPE だけ）
    printp("Phase 9: APPLICATION_NUMBER map start")
    app_numbers = list(OrderedDict.fromkeys(
        [str(d.get("APPLICATION_NUMBER","")).strip() for d in merged_docs if str(d.get("APPLICATION_NUMBER","")).strip()]
    ))
    # print(f"[INFO] Posting second query for {len(app_numbers)} APPLICATION_NUMBERs ...")
    app_map = build_appnum_to_pub_map(app_numbers, api_key)
    printp("Phase 9 done")

    # 10) ★ DWPI_ACCESSION_NUMBER をキーにファミリーメンバー（DWPI_PUBLICATION_NUMBER）を取得
    printp("Phase 10: DWPI family start")
    acc_list = list(OrderedDict.fromkeys(
        [str(d.get("DWPI_ACCESSION_NUMBER","")).strip() for d in merged_docs if str(d.get("DWPI_ACCESSION_NUMBER","")).strip()]
    ))
    # print(f"[INFO] Posting DWPI family query for {len(acc_list)} DWPI_ACCESSION_NUMBERs ...")
    printp(f"Posting DWPI family query for {len(acc_list)} DWPI_ACCESSION_NUMBERs ...")
    fam_map = build_acc_to_dwpi_family_map(acc_list, api_key)
    printp("Phase 10 done")

    # 11) 出力行を構築（「国コード」「特許分類」付き）
    printp("Phase 11: build output rows start")
    rows = build_output_rows(merged_docs, app_map, fam_map)    
    # rows_iter = iter_output_rows(merged_docs, app_map, fam_map)  # ストリーミング版に切替する場合
    printp("Phase 11 done: yielding rows")
    # return rows_iter
    return rows


def timestamp_str(t: datetime | None = None) -> str:
    """
    YYYYMMDD_HHMMSS 形式のタイムスタンプ文字列を返す。
    デフォルトは現在のローカル時刻。
    """
    t = t or datetime.now()
    return t.strftime("%Y%m%d_%H%M%S")


# def _quick_test_strip():
#     s = '1. A claim text &lt;tsip:img src="X.GIF"/&gt; and <b>bold</b> end.'
#     out = strip_xml_tags(s)
#     print("[TEST] IN :", s)
#     print("[TEST] OUT:", out)
#     # 期待: "1. A claim text and bold end." （タグと img が除去され、項番は残る）
#     # ① エスケープ版
#     print(strip_xml_tags('X &lt;b&gt;bold&lt;/b&gt; Y'))  # 期待: "X bold Y"
#     # ② 実体版
#     print(strip_xml_tags('X <b>bold</b> Y'))          # 期待: "X bold Y"
# _quick_test_strip()

if __name__ == "__main__":
    rows = main()
    if rows:
        # write_csv(rows, fields=OUTPUT_FIELDS, path="result.csv")
        # 保存先ディレクトリを変えたい場合はここで指定（例：out/）
        out_dir = pathlib.Path("other")  # pathlib.Path("."), pathlib.Path("out") など
        out_dir.mkdir(parents=True, exist_ok=True)

        ts = timestamp_str()  # 例: 20260218_101230
        out_path = out_dir / f"result_{ts}.csv"
        write_csv(rows, fields=OUTPUT_FIELDS, path=str(out_path))

