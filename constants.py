# -*- coding: utf-8 -*-
"""出力項目の定義・表示名マッピング・API リクエスト項目の定数。"""

import re
from collections import OrderedDict

# Phase 1: patents/search で取得する最小項目
# GUID取得を主目的にしつつ、未返却判定のため PUBLICATION_NUMBER は保持する。
PHASE1_SEARCH_FIELDS = [
    "PUBLICATION_NUMBER",
    "GUID",
]

# 公報番号ベース補完（get_dsi.py と同系統の検索）
PHASE1_SEARCH_BY_PUB_FIELDS = [
    "PUBLICATION_NUMBER",
    "DSI_STRENGTH_INDEX",
]

# Phase 1 補完: patents/document/json で GUID から取得する項目
PHASE1_DOC_FIELDS = [
    "GUID",
    "DWPI_ACCESSION_NUMBER",
    "PUBLICATION_NUMBER",
    "DEAD_ALIVE_STATUS",
    "APPLICATION_NUMBER",
    "GRANT_DATE",
    "DWPI_TITLE",
]

# Clarivate 検索に投げる PUBLICATION_NUMBER の簡易バリデーション
PUBNUM_RE = re.compile(r"^[A-Z]{2}[0-9A-Z]+$")

# 単票（1公報=1リクエスト）再取得の上限。レート制限と長時間ブロックを避ける。
SINGLE_RETRY_LIMIT = 50

DEFAULT_FAMILY_COUNTRIES = ["JP", "US", "EP", "CN", "KR"]
FAMILY_COUNTRY_OPTIONS = [
    "JP", "US", "EP", "CN", "KR", "WO", "DE", "FR", "GB", "CA", "AU", "TW", "IN", "BR",
]

DISPLAY_TO_OUTPUT_FIELD = {
    "DWPIファミリーメンバー": "DWPIファミリ",
    "五庁有効ファミリー": "五庁有効ファミリ",
    "五庁失効ファミリー": "五庁失効ファミリ",
    "その他ファミリー": "その他ファミリ",
    "その他": "OTHER",
}

REQUIRED_FIELDS_DISPLAY = [
    "国コード",
    "ファミリ番号",
    "PDFリンク",
    "公報番号",
    "公開日",
    "ステータス",
    "出願人/権利者",
    "タイトル",
    "公開番号",
    "登録番号",
    "出願日",
    "出願番号",
    "優先権情報",
    "特許分類",
    "五庁有効ファミリ",
    "五庁失効ファミリ",
    "その他ファミリ",
]

FIELD_ORDER_DISPLAY = [
    "国コード",
    "ファミリ番号",
    "PDFリンク",
    "Espacenetリンク",
    "J-PlatPatリンク",
    "公報番号",
    "分類コード",
    "ランク",
    "その他",
    "MEMO1",
    "MEMO2",
    "公開日",
    "ステータス",
    "出願人/権利者",
    "出願人コード",
    "タイトル",
    "DWPIタイトル",
    "発明者",
    "公開番号",
    "登録番号",
    "登録日",
    "出願日",
    "出願番号",
    "優先権情報",
    "特許分類",
    "DWPIファミリ",
    "五庁有効ファミリ",
    "五庁失効ファミリ",
    "その他ファミリ",
    "DSI index",
    "抄録",
    "DWPI抄録（新規性）",
    "DWPI抄録（優位性）",
    "DWPI抄録（用途）",
    "請求項1",
    "独立請求項",
    "全請求項",
]

OPTIONAL_FIELD_DEFAULTS = {
    "分類コード": True,
    "ランク": True,
    "その他": False,
    "MEMO1": False,
    "MEMO2": False,
    "発明者": False,
    "出願人コード": False,
    "登録日": False,
    "DWPIタイトル": False,
    "DWPIファミリ": False,
    "抄録": False,
    "DWPI抄録（新規性）": False,
    "DWPI抄録（優位性）": False,
    "DWPI抄録（用途）": False,
    "DSI index": False,
    "請求項1": False,
    "独立請求項": False,
    "全請求項": False,
    "Espacenetリンク": False,
    "J-PlatPatリンク": False,
}

# 公報番号から生成するリンク列（API・入力ファイルを使わない）
LINK_FIELDS = {"Espacenetリンク", "J-PlatPatリンク"}

DISABLED_OPTIONAL_FIELDS: set[str] = set()

OPTIONAL_CHECKBOX_LABELS = {
    "分類コード": "分類コード (CODE)",
    "ランク": "ランク (RANK)",
    "その他": "OTHER",
}

# UI 上で「*」マーカーを付けない項目（＝入力ファイル優先の対象外）
UNMARKED_FIELDS = {
    "分類コード",
    "ランク",
    "その他",
    "MEMO1",
    "MEMO2",
    "特許分類",
    "出願人コード",
    "発明者",
    "登録日",
    "DSI index",
    "ステータス",
    "公開番号",
    "登録番号",
    "優先権情報",
    "五庁有効ファミリ",
    "五庁失効ファミリ",
    "その他ファミリ",
    "請求項1",
    "独立請求項",
    "Espacenetリンク",
    "J-PlatPatリンク",
}

INPUT_ONLY_FIELDS = {"分類コード", "ランク", "その他", "OTHER", "PDFリンク", "MEMO1", "MEMO2"}

FAMILY_OUTPUT_FIELDS = {"DWPIファミリ", "五庁有効ファミリ", "五庁失効ファミリ", "その他ファミリ"}
HEAVY_OUTPUT_FIELDS = {"特許分類", "出願人/権利者", "出願人コード", "発明者"}
PHASE1_DOC_DEPENDENT_FIELDS = {"ステータス", "出願番号", "登録日", "ファミリ番号", "DWPIタイトル", "公開番号", "登録番号"}

INPUT_FIELD_CANDIDATES = {
    "国コード": ["国コード", "国名コード", "COUNTRY", "COUNTRY_CODE"],
    "ファミリ番号": ["ファミリ番号", "ファミリー番号", "DWPI アクセッション番号", "DWPI_ACCESSION_NUMBER", "FAMILY_NUMBER"],
    "公報番号": ["公報番号", "PUBLICATION NUMBER", "PUBLICATION_NUMBER"],
    "分類コード": ["分類コード", "CODE"],
    "ランク": ["ランク", "RANK"],
    "OTHER": ["OTHER"],
    "MEMO1": ["MEMO1", "MEMO 1"],
    "MEMO2": ["MEMO2", "MEMO 2"],
    "PDFリンク": ["PDFリンク", "PDF コピー", "PDF copy"],
    "公開日": ["公開日", "公報発行日", "PUBLICATION_DATE"],
    "ステータス": ["ステータス", "無効/有効", "STATUS", "DEAD_ALIVE_STATUS"],
    "出願人/権利者": ["出願人/権利者", "譲受人/出願人", "ASSIGNEE_NAME", "ASSIGNEE"],
    "タイトル": ["タイトル", "タイトル (英語)", "TITLE", "TITLES.TEXT"],
    "DWPIタイトル": ["タイトル - DWPI", "Title - DWPI"],
    "出願人コード": ["出願人コード", "ASSIGNEE_CODE"],
    "発明者": ["発明者", "INVENTOR", "INVENTOR_NAME"],
    "公開番号": ["公開番号"],
    "登録番号": ["登録番号"],
    "登録日": ["登録日", "GRANT_DATE"],
    "出願日": ["出願日", "APPLICATION_DATE"],
    "出願番号": ["出願番号", "APPLICATION_NUMBER"],
    "特許分類": ["特許分類", "PATENT_CLASSIFICATION"],
    "DWPIファミリ": ["DWPIファミリ", "DWPIファミリーメンバー", "DWPI ファミリーメンバー", "DWPI_FAMILY_MEMBER"],
    "五庁有効ファミリ": ["五庁有効ファミリ", "五庁有効ファミリー"],
    "五庁失効ファミリ": ["五庁失効ファミリ", "五庁失効ファミリー"],
    "その他ファミリ": ["その他ファミリ", "その他ファミリー"],
    "DSI index": ["DSI index", "DSI_INDEX", "DSI_STRENGTH_INDEX"],
    "DWPI抄録（新規性）": ["DWPI抄録（新規性）", "抄録 - DWPI 新規性", "DWPI_ABSTRACT_NOVELTY"],
    "DWPI抄録（優位性）": ["DWPI抄録（優位性）", "抄録 - DWPI 優位性", "DWPI_ABSTRACT_ADVANTAGE"],
    "DWPI抄録（用途）": ["DWPI抄録（用途）", "抄録 - DWPI 用途", "DWPI_ABSTRACT_USE"],
    "抄録": ["抄録 (英語)"],
    "請求項1": ["請求項1", "FIRST_CLAIM"],
    "独立請求項": ["独立請求項", "INDEPENDENT_CLAIMS"],
    "全請求項": ["全請求項", "請求項 (英語)", "CLAIMS"],
}

# Excel/画面表示で共用する列幅
COLUMN_WIDTHS = {
    "国コード": 8, "国名コード": 8, "ステータス": 8,
    "ファミリ番号": 12,
    "公報番号": 17, "公開番号": 17, "登録番号": 16, "出願番号": 16,
    "分類コード": 14, "ランク": 14, "その他": 14, "OTHER": 14, "MEMO1": 14, "MEMO2": 14,
    "公開日": 11, "出願日": 11, "登録日": 11,
    "出願人/権利者": 30, "特許分類": 30, "優先権情報": 30,
    "五庁有効ファミリ": 30, "五庁失効ファミリ": 30, "その他ファミリ": 30,
    "DWPIファミリ": 30, "発明者": 20,
    "PDFリンク": 5,
    "Espacenetリンク": 16, "J-PlatPatリンク": 16,
    "タイトル": 36, "DWPIタイトル": 36, "抄録": 36,
    "DWPI抄録（新規性）": 36, "DWPI抄録（優位性）": 36, "DWPI抄録（用途）": 36,
    "請求項1": 36, "独立請求項": 36, "全請求項": 36,
}


def to_output_field(display_name: str) -> str:
    return DISPLAY_TO_OUTPUT_FIELD.get(display_name, display_name)


def normalize_family_countries(countries: list[str]) -> list[str]:
    cleaned = [str(c).strip().upper() for c in countries if str(c).strip()]
    return list(OrderedDict.fromkeys(cleaned))


def family_country_options_for_publication_numbers(
    publication_numbers: list[str],
) -> list[str]:
    options = list(FAMILY_COUNTRY_OPTIONS)
    seen = set(options)
    for publication_number in publication_numbers:
        normalized = str(publication_number).strip().upper()
        if PUBNUM_RE.fullmatch(normalized):
            country = normalized[:2]
            if country not in seen:
                options.append(country)
                seen.add(country)
    return options


def build_family_output_labels(selected_countries: list[str]) -> dict[str, str]:
    """選択国が既定の五庁と異なる場合、ファミリ列名に国名ラベルを付ける。"""
    selected = normalize_family_countries(selected_countries)
    if selected == DEFAULT_FAMILY_COUNTRIES:
        return {
            "五庁有効ファミリ": "五庁有効ファミリ",
            "五庁失効ファミリ": "五庁失効ファミリ",
            "その他ファミリ": "その他ファミリ",
        }

    selected_label = ", ".join(selected)
    return {
        "五庁有効ファミリ": f"{selected_label}有効ファミリ",
        "五庁失効ファミリ": f"{selected_label}失効ファミリ",
        "その他ファミリ": "その他ファミリ",
    }


def needs_input_priority_marker(display_name: str) -> bool:
    """UI 表示名に「*」マーカーを付ける対象かを返す。"""
    return display_name not in UNMARKED_FIELDS


def ui_label_with_marker(display_name: str, base_label: str | None = None) -> str:
    label = display_name if base_label is None else base_label
    return f"{label}*" if needs_input_priority_marker(display_name) else label
