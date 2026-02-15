# -*- coding: utf-8 -*-
import sys
import os
import re
import math
import json
import requests
import pandas as pd
from typing import Dict, List, Optional

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QPushButton, QLabel, QFileDialog,
    QTableView, QTabWidget, QRadioButton, QCheckBox, QHBoxLayout, QGroupBox,
    QSizePolicy, QGridLayout, QInputDialog, QMessageBox
)
from PySide6.QtCore import Qt, QAbstractTableModel, QThread, Signal


# =========================
# Helper functions for DWPI family parsing
# =========================
_date_re = re.compile(r'_(\d{8})$')  # GUID末尾のYYYYMMDD

def _parse_date_yyyymmdd(record: dict) -> int:
    """日付をYYYYMMDDの整数へ。PUBLICATION_DATE優先、なければGUID末尾を参照。"""
    raw = record.get("PUBLICATION_DATE")
    if raw:
        s = str(raw).strip()
        s8 = re.sub(r'\D', '', s)
        if len(s8) >= 8:
            try:
                return int(s8[:8])
            except Exception:
                pass
    guid = str(record.get("GUID") or "")
    m = _date_re.search(guid)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            pass
    return 0

def _extract_dead_alive_map(raw: object) -> dict:
    """Extract DEAD_ALIVE_STATUS map for JP/US/EP/CN/KR."""
    out = {}
    if raw is None:
        return out
    if isinstance(raw, dict):
        for k, v in raw.items():
            kk = str(k).strip().upper()
            if kk in ("JP", "US", "EP", "CN", "KR"):
                s = str(v or "").strip().upper()
                if s:
                    out[kk] = s[0]
        return out
    if isinstance(raw, list):
        raw = ";".join(map(lambda x: str(x or ""), raw))
    try:
        txt = str(raw)
    except Exception:
        return out
    s = txt.upper()
    for m in re.findall(r"\b(JP|US|EP|CN|KR)\b\s*[:=]\s*([AID])", s):
        out[m[0]] = m[1]
    for m in re.findall(r"\b(JP|US|EP|CN|KR)\b\s*[\(\s]*([AID])\b", s):
        if m[0] not in out:
            out[m[0]] = m[1]
    if not out:
        parts = re.split(r"[,;]", s)
        for p in parts:
            mm = re.search(r"\b(JP|US|EP|CN|KR)\b.*?([AID])", p)
            if mm:
                out[mm.group(1)] = mm.group(2)
    return out

def _classify_five_offices_status(status_map: dict) -> tuple:
    """五庁（JP,US,EP,CN,KR）について、(有効, 失効, その他)を判定。"""
    target = ("JP", "US", "EP", "CN", "KR")
    seen = []
    for k in target:
        v = status_map.get(k)
        if v:
            seen.append(v.upper())
    if not seen:
        return (0, 0, 1)
    sset = set(seen)
    if sset.issubset({"A", "I"}):
        return (1, 0, 0)
    if sset.issubset({"D"}):
        return (0, 1, 0)
    return (0, 0, 1)


# =========================
# DataFrame <-> Qt Model
# =========================
class PandasModel(QAbstractTableModel):
    def __init__(self, df=pd.DataFrame(), parent=None):
        super().__init__(parent)
        self._df = df.copy()

    def rowCount(self, parent=None):
        return len(self._df.index)

    def columnCount(self, parent=None):
        return len(self._df.columns)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role != Qt.DisplayRole:
            return None
        value = self._df.iat[index.row(), index.column()]
        return str(value) if pd.notna(value) else ""

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return str(self._df.columns[section])
        else:
            return str(self._df.index[section])

    def setDataFrame(self, df):
        self.beginResetModel()
        self._df = df.copy()
        self.endResetModel()


# =========================
# Excel Reader
# =========================
class ExcelReader:
    def __init__(self, file_path=None):
        self.file_path = file_path
        self.header_row = None  # 検出したヘッダ行(0始まり)を保存

    def read(self, file_path=None, keyword="公報番号", preview_rows=5):
        path = file_path or self.file_path
        if not path:
            raise ValueError("No file path provided to ExcelReader.read()")
        try:
            preview = pd.read_excel(path, header=None, nrows=preview_rows,
                                    engine="openpyxl", dtype=str)
            self.header_row = None
            for i in range(len(preview)):
                row = preview.iloc[i].astype(str)
                if row.str.contains(keyword, na=False).any():
                    self.header_row = i
                    break
            header_param = self.header_row if self.header_row is not None else 0
            df = pd.read_excel(path, header=header_param, engine="openpyxl")
            return df
        except FileNotFoundError:
            raise
        except Exception as e:
            print(f"Error reading the Excel file: {e}")
            return None


# =========================
# Main View (UI)
# =========================
class MainView(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Excel Reader")
        self.setGeometry(100, 100, 1000, 700)

        self.layout = QVBoxLayout(self)
        self.info_label = QLabel("Load an Excel file to display its contents.")
        self.layout.addWidget(self.info_label)

        self.load_button = QPushButton("Load Excel File")
        self.layout.addWidget(self.load_button)

        self.tabs = QTabWidget()

        # Tab 1: All data
        self.table_all = QTableView()
        self.model_all = PandasModel(pd.DataFrame())
        self.table_all.setModel(self.model_all)
        self.tabs.addTab(self.table_all, "All Data")

        # Tab 2: Relevant only
        self.table_relevant = QTableView()
        self.model_relevant = PandasModel(pd.DataFrame())
        self.table_relevant.setModel(self.model_relevant)
        self.tabs.addTab(self.table_relevant, "Relevant")

        # Tab 3: Retrieval
        self.retrieval_tab = QWidget()
        r_layout = QVBoxLayout(self.retrieval_tab)

        # ===== 標準項目（チェックボックス群） =====
        standard_group = QGroupBox("標準項目")
        grid = QGridLayout(standard_group)
        columns = 5
        standard_items = [
            ("国名コード", "country_code"),
            ("ファミリ番号", "family_id"),
            ("公報番号", "publication_id"),
            ("公開番号", "pub_no"),                 # ← pending
            ("登録番号", "reg_no"),                 # ← pending
            ("出願番号", "app_no"),
            ("出願日", "app_date"),
            ("特許分類", "patent_class"),           # ← pending
            ("優先権情報", "priority_info"),        # ← pending
            ("五庁有失効/その他ファミリ", "valid_family_5offices"),  # ← pending
            ("PDFリンク", "pdf"),                   # ← pending
            ("法的状況", "legal_status"),           # ← pending
        ]
        self.standard_checkboxes = {}
        n_items = len(standard_items)
        rows = math.ceil(n_items / columns)
        for idx, (label, key) in enumerate(standard_items):
            cb = QCheckBox(label)
            cb.setChecked(True)
            self.standard_checkboxes[key] = cb
            col = idx // rows
            row = idx % rows
            grid.addWidget(cb, row, col)
        r_layout.addWidget(standard_group)

        # 上段オプション群（左：ラジオ、右：オプション）
        top_layout = QHBoxLayout()
        left_layout = QVBoxLayout()

        # Radio group 1
        rb_group1 = QGroupBox("出願人/権利者")
        rb_layout1 = QVBoxLayout(rb_group1)
        self.rb_name1 = QRadioButton("通常：[譲受人 - 標準化] > [譲受人/出願人] > [譲受人 - DWPI]")
        self.rb_name2 = QRadioButton("「譲受人-米国-最新」 > 「米国再譲渡-譲受人-最新」をさらに優先")
        self.rb_name1.setChecked(True)
        rb_layout1.addWidget(self.rb_name1)
        rb_layout1.addWidget(self.rb_name2)

        # Radio group 2
        rb_group2 = QGroupBox("タイトル")
        rb_layout2 = QVBoxLayout(rb_group2)
        self.rb_title1 = QRadioButton("タイトル(英語)")
        self.rb_title2 = QRadioButton("タイトル(日本語優先)")
        self.rb_title1.setChecked(True)
        rb_layout2.addWidget(self.rb_title1)
        rb_layout2.addWidget(self.rb_title2)
        self.cb_dwpi_title = QCheckBox("DWPIタイトル")
        rb_layout2.addWidget(self.cb_dwpi_title)

        left_layout.addWidget(rb_group1)
        left_layout.addWidget(rb_group2)

        # Optional checkboxes
        cb_group3 = QGroupBox("オプション")
        layout3 = QVBoxLayout(cb_group3)
        self.cb_claim1 = QCheckBox("請求項1")             # ← pending
        self.cb_ind_claims = QCheckBox("独立請求項")       # ← pending
        self.cb_all_claims = QCheckBox("全請求項")         # ← pending
        self.cb_abstract_en = QCheckBox("抄録(オリジナル)") # ← pending
        self.cb_abstract_dwpi = QCheckBox("抄録(DWPI)")    # ← pending
        self.cb_dwpi_family = QCheckBox("DWPI ファミリーメンバー")  # ← 表示ラベル統一
        self.cb_dsi = QCheckBox("DSI index")

        layout3.addWidget(self.cb_claim1)
        layout3.addWidget(self.cb_ind_claims)
        layout3.addWidget(self.cb_abstract_en)
        layout3.addWidget(self.cb_abstract_dwpi)
        layout3.addWidget(self.cb_dwpi_family)
        layout3.addWidget(self.cb_dsi)

        top_layout.addLayout(left_layout)
        top_layout.addWidget(cb_group3)
        r_layout.addLayout(top_layout)

        # スクリーナ優先
        screener_group = QGroupBox("データ取得方式")
        screener_layout = QVBoxLayout(screener_group)
        self.cb_screener_first = QCheckBox("スクリーナ優先（読み込み済みデータを優先使用）")
        self.cb_screener_first.setChecked(False)
        screener_layout.addWidget(self.cb_screener_first)
        r_layout.addWidget(screener_group)

        # Retrieve ボタン
        self.retrieval_button = QPushButton("Retrieve")
        r_layout.addWidget(self.retrieval_button, alignment=Qt.AlignRight)

        # Retrieval 結果表示テーブル
        self.retrieval_table = QTableView()
        self.model_retrieval = PandasModel(pd.DataFrame())
        self.retrieval_table.setModel(self.model_retrieval)
        self.retrieval_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        r_layout.addWidget(self.retrieval_table, 1)

        self.tabs.addTab(self.retrieval_tab, "Retrieval")
        self.layout.addWidget(self.tabs)

        self._controller = None

    def set_controller(self, controller):
        self._controller = controller
        if hasattr(controller, "on_retrieve"):
            self.retrieval_button.clicked.connect(controller.on_retrieve)

    def get_file_path(self):
        options = QFileDialog.Options()
        file_name, _ = QFileDialog.getOpenFileName(
            self, "Open Excel File", "", "Excel Files (*.xlsx; *.xls; *.xlsm)", options=options
        )
        return file_name

    def get_retrieval_options(self) -> dict:
        name_source = "name1" if self.rb_name1.isChecked() else "name2"
        title_pref = "title1" if self.rb_title1.isChecked() else "title2"
        return {
            "name_source": name_source,
            "claim1": self.cb_claim1.isChecked(),
            "ind_claims": self.cb_ind_claims.isChecked(),
            "abstract_en": self.cb_abstract_en.isChecked(),
            "abstract_dwpi": self.cb_abstract_dwpi.isChecked(),
            "dsi": self.cb_dsi.isChecked(),
            "dwpi_title": self.cb_dwpi_title.isChecked(),
            "dwpi_family": self.cb_dwpi_family.isChecked(),  # ★ 追加
            "output": title_pref,
            "screener_first": self.cb_screener_first.isChecked(),
        }

    def update_ui(self, df: pd.DataFrame, filtered: pd.DataFrame = None, header_row=None, missing_cols=None):
        msg = f"Loaded: {len(df)} rows x {len(df.columns)} cols"
        if header_row is not None:
            msg += f" (header row: {header_row})"
        if missing_cols:
            msg += f" — missing columns: {', '.join(missing_cols)}"
        self.info_label.setText(msg)

        # All Data
        self.model_all.setDataFrame(df)

        # Relevant
        if filtered is None:
            self.model_relevant.setDataFrame(pd.DataFrame())
            rel_text = "Relevant"
        else:
            self.model_relevant.setDataFrame(filtered)
            rel_text = f"Relevant ({len(filtered)} rows x {len(filtered.columns)} cols)"
        idx = self.tabs.indexOf(self.table_relevant)
        if idx != -1:
            self.tabs.setTabText(idx, rel_text)

    def show_error(self, message: str):
        self.info_label.setText(f"Error: {message}")
        self.model_all.setDataFrame(pd.DataFrame())
        self.model_relevant.setDataFrame(pd.DataFrame())


# =========================
# 名前抽出（既存の関数）
# =========================
_ASIAN_RE = re.compile(
    r'['
    r'\u2E80-\u2EFF'   # CJK Radicals Supplement
    r'\u3000-\u303F'   # CJK Symbols and Punctuation
    r'\u31C0-\u31EF'   # CJK Strokes
    r'\u3400-\u4DBF'   # CJK Unified Ideographs Extension A
    r'\u4E00-\u9FFF'   # CJK Unified Ideographs
    r'\uF900-\uFAFF'   # CJK Compatibility Ideographs
    r'\U00020000-\U0002A6DF'  # CJK Ext B
    r'\U0002A700-\U0002B73F'  # CJK Ext C
    r'\U0002B740-\U0002B81F'  # CJK Ext D
    r'\U0002B820-\U0002CEAF'  # CJK Ext E
    r'\U0002CEB0-\U0002EBEF'  # CJK Ext F
    r'\U00030000-\U0003134F'  # CJK Ext G
    r'\U00031350-\U000323AF'  # CJK Ext H
    r'\u3040-\u309F'   # Hiragana
    r'\u30A0-\u30FF'   # Katakana
    r'\u31F0-\u31FF'   # Katakana Phonetic Extensions
    r'\uFF66-\uFF9F'   # Halfwidth Katakana
    r'\u1100-\u11FF'   # Hangul Jamo
    r'\u3130-\u318F'   # Hangul Compatibility Jamo
    r'\uA960-\uA97F'   # Hangul Jamo Extended-A
    r'\uAC00-\uD7AF'   # Hangul Syllables
    r'\uD7B0-\uD7FF'   # Hangul Jamo Extended-B
    r']'
)
_LATIN_PRESENT_RE = re.compile(r'[A-Za-z\u00C0-\u024F]')


def extract_english_names(cell: object) -> str:
    if pd.isna(cell):
        return ""
    s = str(cell)
    parts = re.split(r'\s*\n\s*', s)
    processed = []
    for p in parts:
        p0 = re.sub(r',.*$', '', p).strip()
        p0 = re.sub(r'\.$', '', p0).strip()
        if not p0:
            continue
        if _ASIAN_RE.search(p0):
            continue
        if not _LATIN_PRESENT_RE.search(p0):
            continue
        processed.append(p0)
    return " \n".join(processed)


# =========================
# API Worker（/patents/search）
# =========================
class ApiWorker(QThread):
    finished = Signal(object, object)  # (json_or_none, error_or_none)

    def __init__(
        self,
        api_key: str,
        pub_numbers: Optional[List[str]] = None,
        limit: int = 100,
        offset: int = 0,
        fields: Optional[List[str]] = None,
        query_alg: str = "BASIC",
        query_field: str = "PUBLICATION_NUMBER",
        query_op: str = "IN",
        values: Optional[List[str]] = None,
        timeout: tuple = (10, 90),   # 接続10s / 読み取り90s
        parent=None
    ):
        super().__init__(parent)
        self.api_key = api_key
        self.pub_numbers = pub_numbers or []
        self.limit = limit
        self.offset = offset
        self.fields = fields
        self.query_alg = query_alg
        self.query_field = query_field
        self.query_op = query_op
        self.values = values
        self.timeout = timeout

    def run(self):
        # 末尾スラッシュなし
        API_URL = "https://api.clarivate.com/patents/search"

        headers = {
            "accept": "application/json",
            "X-ApiKey": self.api_key,
            "Content-Type": "application/json",
        }

        vals = self.values if self.values is not None else (self.pub_numbers or [])

        if self.query_alg.upper() == "SQL":
            # 正規化: 文字列化 + strip + 空要素除去
            vals_norm = [str(v).strip() for v in vals if str(v).strip()]
            value_str = ",".join(vals_norm)

            payload = {
                "QUERY": {
                    "ALG": "SQL",
                    "FIELD": self.query_field,
                    "OP": self.query_op,
                    "VALUE": value_str,
                },
                "LIMIT": self.limit,
                "OFFSET": self.offset,
            }
        else:
            # BASIC のときは list
            payload = {
                "QUERY": [{
                    "ALG": "BASIC",
                    "FIELD": self.query_field,
                    "OP": self.query_op,
                    "VALUE": vals,
                }],
                "LIMIT": self.limit,
                "OFFSET": self.offset,
            }

        if self.fields:
            payload["FIELDS"] = self.fields

        try:
            r = requests.post(API_URL, headers=headers, json=payload, timeout=self.timeout)
            r.raise_for_status()
            js = r.json()
            self.finished.emit(js, None)
        except Exception as e:
            err = str(e)
            try:
                resp_text = getattr(e, 'response').text
                err += f"\n response: {resp_text}"
            except Exception:
                pass
            self.finished.emit(None, err)


# =========================
# Main Controller
# =========================
class MainController:
    # ---- 固定マッピング（仕様） ----
    KEY_TO_LABEL: Dict[str, str] = {
        "country_code": "国名コード",
        "family_id": "ファミリ番号",
        "publication_id": "公報番号",
        "pub_no": "公開番号",         # pending
        "reg_no": "登録番号",         # pending
        "app_no": "出願番号",
        "app_date": "出願日",
        "patent_class": "特許分類",    # pending
        "priority_info": "優先権情報", # pending
        "valid_family_5offices": "五庁有失効/その他ファミリ",  # pending
        "pdf": "PDFリンク",            # pending
        "legal_status": "法的状況",     # pending
        # options
        "claim1": "請求項1",           # pending
        "ind_claims": "独立請求項",     # pending
        "all_claims": "全請求項",       # pending
        "abstract_en": "抄録(オリジナル)",  # pending
        "abstract_dwpi": "抄録(DWPI)",      # pending
        "dwpi_title": "DWPIタイトル",
        "dwpi_family": "DWPI ファミリーメンバー",  # ← 統一
        "dsi": "DSI index",
    }

    # 内部キー -> APIフィールド（pending 以外）
    KEY_TO_API: Dict[str, str] = {
        "family_id": "DWPI_ACCESSION_NUMBER",
        "publication_id": "PUBLICATION_NUMBER",
        "app_no": "APPLICATION_NUMBER",
        "app_date": "APPLICATION_DATE",
        "dwpi_title": "DWPI_TITLE",
        "dsi": "DSI_STRENGTH_INDEX",
    }

    # pending 項目（列だけ作成）
    PENDING_KEYS = {
        "pub_no", "reg_no", "patent_class", "priority_info", "valid_family_5offices",
        "pdf", "legal_status", "claim1", "ind_claims", "abstract_en", "abstract_dwpi"
    }

    def __init__(self, view: MainView):
        self.view = view
        self.view.set_controller(self)
        self.view.load_button.clicked.connect(self.load_excel_file)
        self.view.retrieval_button.clicked.connect(self.on_retrieve)

        # 内部状態
        self._need_family: bool = False
        self._need_family_split: bool = False  # ★ 五庁分類フラグ
        self._need_family_dwpi_only: bool = False  # ★ DWPI ファミリーメンバーチェックの状態
        self._final_after_first: Optional[pd.DataFrame] = None
        self._api_worker: Optional[ApiWorker] = None
        self._fam_worker: Optional[ApiWorker] = None
        self._merge_left_df: Optional[pd.DataFrame] = None
        self._last_fields: Optional[List[str]] = None
        self._screener_first: bool = False
        self._pub_field_for_merge: str = "PUBLICATION_NUMBER"

        # 2回目に使用する「API由来の fam_ids」を保持
        self._fam_ids_series_from_api: Optional[pd.Series] = None

        # 2回目バッチ用
        self._fam_batches: List[List[str]] = []
        self._fam_rows_accum: List[dict] = []
        self._fam_batch_size: int = 200
        self._api_key: str = ""

        # Relevant へ残す列
        self.desired_columns = [
            "DWPI アクセッション番号",
            "公報番号",
            "PDF コピー",
            "譲受人/出願人",
            "タイトル (英語)",
            "出願番号",
            "出願日",
            "公報発行日",
            "DWPI ファミリーメンバー",  # ← 表示名と一致
        ]

    # -------------------
    # Excel 読み込み
    # -------------------
    def load_excel_file(self):
        file_path = self.view.get_file_path()
        if not file_path:
            return

        reader = ExcelReader()
        df = reader.read(file_path)
        if df is None:
            self.view.show_error("Failed to read the Excel file.")
            return

        # All Data 表示用
        df_all = df.copy()

        # 出願人/権利者の英語抽出（任意）
        name_candidates = ["出願人/権利者", "譲受人/出願人", "出願人"]
        target_name_col = next((c for c in name_candidates if c in df_all.columns), None)
        if target_name_col:
            df_all[target_name_col] = df_all[target_name_col].apply(extract_english_names)

        # Relevant 抽出（JUDGMENT/JUDGEMENT 列）
        judgment_col = None
        possible_names = {"JUDGMENT", "JUDGEMENT"}
        for col in df.columns:
            if str(col).strip().upper() in possible_names:
                judgment_col = col
                break

        if judgment_col is None:
            self.view.update_ui(df_all, filtered=pd.DataFrame(),
                                header_row=reader.header_row, missing_cols=["JUDGMENT / JUDGEMENT"])
            return

        filtered = df[df[judgment_col].astype(str).str.strip().str.lower() == "relevant"]

        # 指定列のみ残す（存在している列のみ）
        cols_present = [c for c in self.desired_columns if c in filtered.columns]
        missing = [c for c in self.desired_columns if c not in filtered.columns]
        selected = filtered[cols_present].copy() if cols_present else pd.DataFrame()

        # 国名コード（Relevant 表示用）
        if '国名コード' in selected.columns:
            selected = selected.drop(columns=['国名コード'])
        if '公報番号' in selected.columns:
            codes = selected['公報番号'].astype(str).str.strip().str[:2].fillna('')
        else:
            codes = pd.Series([''] * len(selected), index=selected.index)
        selected.insert(0, '国名コード', codes)

        self.view.update_ui(df_all, filtered=selected, header_row=reader.header_row,
                            missing_cols=missing if missing else None)

    # -------------------
    # Retrieval
    # -------------------
    def on_retrieve(self):
        # Relevant タブのデータを取得
        df = getattr(self.view.model_relevant, "_df", None)
        if df is None or df.empty:
            self.view.show_error("Relevant タブにデータがありません。まずファイルを読み込み、Relevant を抽出してください。")
            return

        options = self.view.get_retrieval_options()
        self._screener_first = options.get("screener_first", False)

        # 公報番号列（マージ・派生に必要）
        pubcols = ["公報番号", "PUBLICATION_NUMBER", "PUBLICATION NUMBER", "PUBLIC_NR"]
        pubcol = next((c for c in df.columns if c in pubcols), None)
        if pubcol is None:
            self.view.show_error("Relevant データに『公報番号』列が必要です。")
            return

        pubs: List[str] = [str(v).strip() for v in df[pubcol].dropna().astype(str).tolist()]
        if not pubs:
            self.view.show_error("公報番号が見つかりません。")
            return

        # 1) ユーザ選択項目
        standard_selected_keys = [key for key, cb in self.view.standard_checkboxes.items() if cb.isChecked()]
        optional_selected_flags = {
            "claim1": options["claim1"],
            "ind_claims": options["ind_claims"],
            "abstract_en": options["abstract_en"],
            "abstract_dwpi": options["abstract_dwpi"],
            "dsi": options["dsi"],
            "dwpi_title": options["dwpi_title"],
            "dwpi_family": options["dwpi_family"],  # ★
        }
        optional_selected_keys = [k for k, v in optional_selected_flags.items() if v]
        self._need_family_dwpi_only = optional_selected_flags.get("dwpi_family", False)  # ★ 元々の DWPI ファミリーメンバーチェック状態を保存
        self._need_family_split = "valid_family_5offices" in standard_selected_keys  # ★ 五庁分類フラグ
        # ★ 五庁分類が ON なら、DWPI ファミリーメンバーのチェックの有無に関わらずファミリー取得
        self._need_family = self._need_family_dwpi_only or self._need_family_split

        # 2) 左側（ローカル）DF のひな形（index=pubs）
        left = pd.DataFrame(index=pubs)

        # Excel ローカル辞書（公報番号でユニーク化）
        local_by_pub = df.drop_duplicates(subset=pubcol).set_index(pubcol)

        # API で取得すべきフィールド集合
        api_fields_needed: set[str] = set()

        # 3) 標準項目
        for key in standard_selected_keys:
            label = self.KEY_TO_LABEL.get(key, key)

            # (a) 国名コード：API不要、pub先頭2文字から生成
            if key == "country_code":
                series = pd.Series([p[:2] if p else "" for p in pubs], index=pubs)
                left[label] = series
                continue

            # (b) dwpi_family は 2 回目で埋めるので空列を持っておく
            if key == "dwpi_family":
                left[label] = pd.NA
                # 2回目で使うので1回目に DWPI_ACCESSION_NUMBER を必ず取得
                api_fields_needed.add(self.KEY_TO_API["family_id"])
                continue

            # (c) pending：列だけ（空）
            if key in self.PENDING_KEYS:
                if key == "valid_family_5offices":
                    # 五庁分類モード：この列は出力しない（代わりに3列を出力）
                    continue
                left[label] = ""
                continue

            # (d) スクリーナ優先
            if self._screener_first:
                candidate_local = {
                    "family_id": "DWPI アクセッション番号",
                    "publication_id": "公報番号",
                    "app_no": "出願番号",
                    "app_date": "出願日",
                    "patent_class": "特許分類",
                    "priority_info": "優先権情報",
                    "valid_family_5offices": "五庁有失効/その他ファミリ",
                    "pdf": "PDFリンク",
                    "legal_status": "法的状況",
                }.get(key)
                used_local = False
                if candidate_local and candidate_local in local_by_pub.columns:
                    left[label] = local_by_pub[candidate_local].reindex(pubs)
                    used_local = True
                if not used_local:
                    api_field = self.KEY_TO_API.get(key)
                    if api_field:
                        api_fields_needed.add(api_field)
                        left[label] = pd.NA
                continue

            # (e) スクリーナ優先 OFF：pending 以外は API 取得
            api_field = self.KEY_TO_API.get(key)
            if api_field:
                api_fields_needed.add(api_field)
                left[label] = pd.NA
            else:
                left[label] = ""

        # 4) オプション項目
        for key in optional_selected_keys:
            label = self.KEY_TO_LABEL.get(key, key)
            if key == "dwpi_family":
                left[label] = pd.NA
                api_field_for_famid = self.KEY_TO_API.get("family_id")
                if api_field_for_famid:
                    api_fields_needed.add(api_field_for_famid)
                continue
            if key in self.PENDING_KEYS:
                left[label] = ""
            else:
                api_field = self.KEY_TO_API.get(key)
                if api_field:
                    api_fields_needed.add(api_field)
                    left[label] = pd.NA

        # マージ用に PUBLICATION_NUMBER を必ず要求（API 取得がある場合）
        if api_fields_needed:
            api_fields_needed.add("PUBLICATION_NUMBER")

        # 5) API 取得不要なら、そのまま出力
        if not api_fields_needed:
            pub_label = self.KEY_TO_LABEL["publication_id"]
            if ("publication_id" in standard_selected_keys) and (pub_label not in left.columns):
                left[pub_label] = pd.Series(left.index, index=left.index)
            final = left.reset_index(drop=True)
            self.view.model_retrieval.setDataFrame(final)
            self.view.info_label.setText(f"スクリーナ優先: ローカルのみで {len(final)} レコードを表示しました。")
            return

        # 6) API キー
        api_key = (
            getattr(self._api_worker, "api_key", "")
            or os.environ.get("IP_DATA_API", "").strip()
        )
        if not api_key:
            key, ok = QInputDialog.getText(self.view, "APIキー入力", "Clarivate API Key (IP_DATA_API):")
            if not ok or not key.strip():
                QMessageBox.warning(self.view, "APIキー未指定", "APIキーが指定されていないため処理を中止します。")
                return
            api_key = key.strip()
            save = QMessageBox.question(
                self.view, "保存確認",
                "入力された API キーを環境変数 IP_DATA_API に保存しますか？\n(Windows の setx を使用)",
                QMessageBox.Yes | QMessageBox.No
            )
            if save == QMessageBox.Yes:
                try:
                    import subprocess
                    subprocess.run(["setx", "IP_DATA_API", api_key], check=True, shell=False)
                    os.environ["IP_DATA_API"] = api_key
                    self.view.info_label.setText("APIキーを環境変数に保存しました。")
                except Exception:
                    self.view.info_label.setText("APIキーは保存されませんでしたが、取得は行います。")

        # 7) API 呼び出し開始（1回目）
        self._api_key = api_key
        self._merge_left_df = left
        self._last_fields = list(api_fields_needed)
        self._fam_ids_series_from_api = None  # リセット

        self.view.retrieval_button.setEnabled(False)
        self.view.info_label.setText(f"API 呼び出し中... {len(pubs)} 公報番号を送信します（ローカルデータとマージ）")

        self._api_worker = ApiWorker(
            api_key=api_key,
            pub_numbers=pubs,
            limit=len(pubs),
            fields=self._last_fields,
            timeout=(10, 90),
            parent=self.view
        )
        self._api_worker.finished.connect(self._on_api_finished_merge)
        self._api_worker.start()

    # -------------------
    # API 結果マージ（1回目完了時）
    # -------------------
    def _on_api_finished_merge(self, js, err):
        # UI 復帰
        self.view.retrieval_button.setEnabled(True)

        if err:
            self.view.show_error(f"API エラー: {err}")
            self._api_worker = None
            return

        # 結果抽出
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

        if not rows:
            self.view.info_label.setText("取得完了（APIは結果を返しませんでした）。")
            self._api_worker = None
            return

        # DataFrame 化
        try:
            df_api = pd.DataFrame(rows)
        except Exception:
            self.view.info_label.setText(f"取得完了: {len(rows)} レコード（JSON 表示）")
            self._api_worker = None
            return

        # 公報番号フィールド特定
        pub_field = None
        for cand in ("PUBLICATION_NUMBER", "publication_number", "Publication_Number"):
            if cand in df_api.columns:
                pub_field = cand
                break
        if pub_field is None:
            for c in df_api.columns:
                if str(c).strip().upper() == "PUBLICATION_NUMBER":
                    pub_field = c
                    break

        if pub_field is None:
            # マージ不可：API の生結果表示
            self.view.model_retrieval.setDataFrame(df_api)
            self.view.info_label.setText(f"取得完了: {len(df_api)} レコードを表示しました（公報番号でのマージ不可）。")
            self._api_worker = None
            return

        df_api[pub_field] = df_api[pub_field].astype(str).str.strip()
        df_api = df_api.set_index(pub_field)

        # 左側（ローカル）
        left = getattr(self, "_merge_left_df", None)
        if left is None:
            self.view.model_retrieval.setDataFrame(df_api.reset_index())
            self.view.info_label.setText(f"取得完了: {len(df_api)} レコード（マージ対象なし）。")
            self._api_worker = None
            return

        # APIフィールド -> 内部キー -> 表示名
        api_to_key = {v: k for k, v in self.KEY_TO_API.items()}
        api_cols_in_df = [c for c in df_api.columns if c in api_to_key]

        final = left.copy()
        final.index = final.index.map(str)

        for api_col in api_cols_in_df:
            key = api_to_key[api_col]
            label = self.KEY_TO_LABEL.get(key, key)
            series = df_api[api_col].reindex(final.index)

            # family_id のシリーズは、2回目の IN に必ず使うため退避（API由来であることが重要）
            if key == "family_id":
                self._fam_ids_series_from_api = series.astype(str).str.strip()

            if label not in final.columns:
                final[label] = series
            else:
                if self._screener_first:
                    # ローカル優先：欠損のみ API で補完
                    final[label] = final[label].where(final[label].notna(), series)
                else:
                    # API 優先：全面置換
                    final[label] = series

        # 「公報番号」列の欠損を index で補完
        pub_label = self.KEY_TO_LABEL["publication_id"]
        if pub_label in final.columns:
            mask = final[pub_label].isna()
            final.loc[mask, pub_label] = pd.Series(final.index, index=final.index)[mask]

        final = final.reset_index(drop=True)
        self._final_after_first = final.copy()

        # ★ DWPIファミリが必要なら 2回目（SQL＋分割バッチ）
        if self._need_family:
            fam_label = self.KEY_TO_LABEL["dwpi_family"]  # "DWPI ファミリーメンバー"
            fam_id_label = self.KEY_TO_LABEL["family_id"] # "ファミリ番号"

            if fam_id_label not in final.columns and self._fam_ids_series_from_api is None:
                # ガード：1回目で取れていなければ中止
                self.view.model_retrieval.setDataFrame(final)
                self.view.info_label.setText(f"取得完了: {len(final)} レコード（ファミリ番号が無いためファミリーメンバーは未取得）。")
                self._api_worker = None
                return

            # 2回目に投げる fam_ids は「API由来」を最優先で使用
            if self._fam_ids_series_from_api is not None:
                fam_ids = (
                    self._fam_ids_series_from_api.dropna()
                        .astype(str).str.strip()
                        .replace({"": pd.NA, "nan": pd.NA, "none": pd.NA, "null": pd.NA})
                        .dropna().unique().tolist()
                )
            else:
                fam_ids = (
                    final[fam_id_label].dropna()
                        .astype(str).str.strip()
                        .replace({"": pd.NA, "nan": pd.NA, "none": pd.NA, "null": pd.NA})
                        .dropna().unique().tolist()
                )

            print(f"[DEBUG] fam_ids(API-based) count = {len(fam_ids)}; sample = {fam_ids[:5]}")

            if not fam_ids:
                self.view.model_retrieval.setDataFrame(final)
                self.view.info_label.setText(f"取得完了: {len(final)} レコード（ファミリIDなしのためファミリーメンバーは無し）。")
                self._api_worker = None
                return

            # 分割バッチ起動
            self._start_family_batches(fam_ids, self._api_key)
            return

        # 2回目不要ならここで確定
        self.view.model_retrieval.setDataFrame(final)
        self.view.info_label.setText(f"取得完了: {len(final)} レコード（ローカルとAPIをマージ）。")

        # cleanup
        try:
            if getattr(self, "_api_worker", None):
                self._api_worker.wait(1000)
        except Exception:
            pass
        self._api_worker = None

    # -------------------
    # 2回目（DWPIファミリ）分割バッチ
    # -------------------
    def _start_family_batches(self, fam_ids: List[str], api_key: str):
        """DWPI_ACCESSION_NUMBER のリストをバッチに分けて逐次検索を開始。"""
        self._fam_batches = [fam_ids[i:i + self._fam_batch_size] for i in range(0, len(fam_ids), self._fam_batch_size)]
        self._fam_rows_accum = []
        if not self._fam_batches:
            self._finish_family_batches()
            return

        self.view.info_label.setText(f"取得中... {len(fam_ids)} ファミリを {len(self._fam_batches)} バッチで検索します。")
        self._run_next_family_batch(api_key)

    def _run_next_family_batch(self, api_key: str):
        if not self._fam_batches:
            self._finish_family_batches()
            return

        batch = self._fam_batches.pop(0)
        self.view.info_label.setText(
            f"DWPIファミリーメンバー取得中... 残り {len(self._fam_batches)} バッチ（今回 {len(batch)} 件）"
        )

        # バッチ用ワーカー（SQL / FIELDS = ACC + PUB + 日付 + DEAD_ALIVE_STATUS）
        self._fam_worker = ApiWorker(
            api_key=api_key,
            pub_numbers=None,
            limit=10000,
            fields=["DWPI_ACCESSION_NUMBER", "DWPI_PUBLICATION_NUMBER", "PUBLICATION_DATE", "GUID", "DEAD_ALIVE_STATUS"],
            query_alg="SQL",
            query_field="DWPI_ACCESSION_NUMBER",
            query_op="IN",
            values=batch,
            timeout=(10, 90),
            parent=self.view
        )
        self._fam_worker.finished.connect(self._on_family_batch_finished)
        self._fam_worker.start()

    def _on_family_batch_finished(self, js, err):
        if err:
            # エラーだが、ここまでの分は生かして続行
            self.view.info_label.setText(f"DWPIファミリーメンバー取得バッチでエラー: {err}\n可能な範囲で続行します。")
        else:
            # rows 抽出（安全化）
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
                self._fam_rows_accum.extend(rows)

        # 次のバッチへ
        try:
            if getattr(self, "_fam_worker", None):
                self._fam_worker.wait(1000)
        except Exception:
            pass
        self._fam_worker = None

        self._run_next_family_batch(self._api_key)

    def _finish_family_batches(self):
        """全バッチの結果を集計し、DWPI ファミリーメンバー列を形成して表示。"""
        final = self._final_after_first.copy() if self._final_after_first is not None else pd.DataFrame()
        if final.empty:
            self.view.model_retrieval.setDataFrame(final)
            self.view.info_label.setText("完了（レコードなし）")
            return

        if not self._fam_rows_accum:
            self.view.model_retrieval.setDataFrame(final)
            self.view.info_label.setText(f"取得完了: {len(final)} レコード（ファミリーメンバーは0件）。")
            return

        fam_df = pd.DataFrame(self._fam_rows_accum)

        # 必須列の特定（大文字小文字の差異に耐性）
        def find_col(df, name_upper):
            for c in df.columns:
                if str(c).strip().upper() == name_upper:
                    return c
            return None

        col_famid = find_col(fam_df, "DWPI_ACCESSION_NUMBER")
        col_pub   = find_col(fam_df, "DWPI_PUBLICATION_NUMBER")
        col_date  = find_col(fam_df, "PUBLICATION_DATE")
        col_guid  = find_col(fam_df, "GUID")
        col_dead  = find_col(fam_df, "DEAD_ALIVE_STATUS")

        fam_id_label = self.KEY_TO_LABEL["family_id"]      # "ファミリ番号"
        fam_label    = self.KEY_TO_LABEL["dwpi_family"]    # "DWPI ファミリーメンバー"
        pub_label    = self.KEY_TO_LABEL["publication_id"] # "公報番号"
        has_valid_family_check = self._need_family_split and col_dead is not None  # ★ フラグと col_dead の両方を確認

        if col_famid is None or col_pub is None or fam_id_label not in final.columns:
            self.view.model_retrieval.setDataFrame(final)
            self.view.info_label.setText(f"取得完了: {len(final)} レコード（ファミリーメンバーは列欠如のため付加できず）。")
            return

        # 文字列化・整形（末尾 '_' 除去）
        fam_df[col_famid] = fam_df[col_famid].astype(str).str.strip()
        fam_df[col_pub]   = fam_df[col_pub].astype(str).str.strip().str.replace(r"_+$", "", regex=True)

        # 日付キー列を追加（ソート用）
        fam_df["__DATE__"] = fam_df.apply(_parse_date_yyyymmdd, axis=1)

        sep = " | "  # ← 1セル内の連結表記を統一
        base_has_pub = pub_label in final.columns

        if has_valid_family_check and col_dead:
            # 五庁分類モード：各ファミリを3列に分生成
            out_family = []
            out_active = []
            out_dead = []
            out_other = []

            for _, row in final.iterrows():
                famid = str(row.get(fam_id_label, "")).strip()
                grp = fam_df[fam_df[col_famid] == famid]
                if grp.empty:
                    out_family.append("")
                    out_active.append("")
                    out_dead.append("")
                    out_other.append("")
                    continue

                # 日付昇順でソート
                grp_sorted = grp.sort_values("__DATE__", ascending=True)

                # 全公報
                all_pubs = []
                # 各公報を五庁バケットに分類
                active_pubs = []
                dead_pubs = []
                other_pubs = []

                seen = set()
                for _, fam_row in grp_sorted.iterrows():
                    pub = str(fam_row.get(col_pub) or "")
                    if not pub or pub in seen:
                        continue
                    seen.add(pub)
                    all_pubs.append(pub)

                    # 国コード推定
                    office = None
                    mm = re.match(r"([A-Z]{2,3})", pub.upper())
                    if mm:
                        cc = mm.group(1)
                        if cc in ("JP", "US", "EP", "CN", "KR"):
                            office = cc
                        else:
                            maybe = cc[:2]
                            if maybe in ("JP", "US", "EP", "CN", "KR"):
                                office = maybe

                    # ステータス判定
                    raw_dead = fam_row.get(col_dead)
                    m = _extract_dead_alive_map(raw_dead)
                    if not m:
                        try:
                            s = (str(raw_dead) or "").strip().upper()
                        except Exception:
                            s = ""
                        if len(s) == 1 and s in ("A", "I", "D") and office:
                            m = {office: s}

                    status = None
                    if office and office in m:
                        status = str(m[office]).strip().upper()[:1]

                    if status in ("A", "I"):
                        active_pubs.append(pub)
                    elif status == "D":
                        dead_pubs.append(pub)
                    else:
                        other_pubs.append(pub)

                out_family.append(sep.join(all_pubs))
                out_active.append(sep.join(active_pubs))
                out_dead.append(sep.join(dead_pubs))
                out_other.append(sep.join(other_pubs))

            # 「DWPI ファミリーメンバー」列は、DWPI ファミリーメンバーチェックが ON の時だけ出力
            if self._need_family_dwpi_only:
                final[fam_label] = out_family
            final["五庁有効"] = out_active
            final["五庁失効"] = out_dead
            final["その他"] = out_other
        else:
            # 通常モード：全家族を1列に
            fam_map = {}
            for acc, grp in fam_df.groupby(col_famid, sort=False):
                grp_sorted = grp.sort_values("__DATE__", ascending=True)
                seen = set()
                pubs = []
                for _, frow in grp_sorted.iterrows():
                    p = str(frow.get(col_pub) or "")
                    if p and p not in seen:
                        seen.add(p)
                        pubs.append(p)
                fam_map[acc] = pubs

            out = []
            for _, row in final.iterrows():
                famid = str(row.get(fam_id_label, "")).strip()
                pubs = fam_map.get(famid, [])
                out.append(sep.join(pubs))
            final[fam_label] = out

        self.view.model_retrieval.setDataFrame(final)
        self.view.info_label.setText(
            f"取得完了: {len(final)} レコード（DWPI ファミリーメンバー付加済み、{len(self._fam_rows_accum)} 件集計）。"
        )

    # -------------------
    # アプリ終了時のクリーンアップ
    # -------------------
    def shutdown(self):
        for worker_attr in ("_api_worker", "_fam_worker"):
            worker = getattr(self, worker_attr, None)
            if worker and worker.isRunning():
                try:
                    worker.wait(3000)
                except Exception:
                    pass


# =========================
# Application wrapper
# =========================
class ExcelReaderApp:
    def __init__(self):
        self.controller: Optional[MainController] = None
        self.view: Optional[MainView] = None

    def run(self):
        self.setup()
        self.view.show()

    def setup(self):
        self.view = MainView()
        self.controller = MainController(self.view)
        self.view.set_controller(self.controller)
        try:
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.controller.shutdown)
        except Exception:
            pass


if __name__ == "__main__":
    qt_app = QApplication(sys.argv)
    app = ExcelReaderApp()
    app.run()
    sys.exit(qt_app.exec())
