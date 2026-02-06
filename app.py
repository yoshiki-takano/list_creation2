import sys
import pandas as pd
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QPushButton, QLabel, QFileDialog,
    QTableView, QTabWidget, QRadioButton, QCheckBox, QHBoxLayout, QGroupBox,
    QSizePolicy, QGridLayout
)
from PySide6.QtCore import Qt, QAbstractTableModel
import re
import os
import json
import requests
from PySide6.QtCore import QThread, Signal
import math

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
        self.layoutAboutToBeChanged.emit()
        self._df = df.copy()
        self.layoutChanged.emit()

class ExcelReader:
    def __init__(self, file_path=None):
        self.file_path = file_path
        self.header_row = None  # 検出したヘッダ行（0始まり）を保存

    def read(self, file_path=None, keyword="公報番号", preview_rows=5):
        path = file_path or self.file_path
        if not path:
            raise ValueError("No file path provided to ExcelReader.read()")

        try:
            preview = pd.read_excel(path, header=None, nrows=preview_rows, engine="openpyxl", dtype=str)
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

        # Tab 3: Retrieval controls
        self.retrieval_tab = QWidget()
        r_layout = QVBoxLayout(self.retrieval_tab)
        
        # ===== 標準項目（チェックボックス群） =====
        standard_group = QGroupBox("標準項目")
        grid = QGridLayout(standard_group)

        # 列数：2 または 3（デフォルト3）
        columns = 5  # ← 2列表示にしたい場合は 2 に変更してください

        # 項目定義（表示テキスト, キー）
        standard_items = [
            ("国名コード", "country_code"),
            ("ファミリ番号", "family_id"),
            ("公報番号", "publication_id"),
            ("公開番号", "pub_no"),
            ("登録番号", "reg_no"),
            ("出願番号", "app_no"),
            ("出願日", "app_date"),
            # ("出願人", "applicant"),
            # ("英語タイトル", "title_en"),
            ("特許分類", "patent_class"),
            ("優先権情報", "priority_info"),
            ("五庁有失効/その他ファミリ", "valid_family_5offices"),
            ("PDFリンク", "pdf"),
            ("法的状況", "legal_status"),
        ]

        # チェックボックスを作成してグリッドへ自動配置（すべて初期チェック）
        self.standard_checkboxes = {}  # 後で参照しやすいように保持      
        n_items = len(standard_items)
        rows = math.ceil(n_items / columns)  # ← 列あたりの行数

        for idx, (label, key) in enumerate(standard_items):
            cb = QCheckBox(label)
            cb.setChecked(True)  # 初期チェック
            self.standard_checkboxes[key] = cb

            # --- 列優先（column-major）配置 ---
            col = idx // rows
            row = idx % rows

            grid.addWidget(cb, row, col)

        # for idx, (label, key) in enumerate(standard_items):
        #     cb = QCheckBox(label)
        #     cb.setChecked(True)  # ← 初期状態をチェック済みにする
        #     self.standard_checkboxes[key] = cb

        #     row = idx // columns
        #     col = idx % columns
        #     grid.addWidget(cb, row, col)

        # # 列幅を均等に
        # for c in range(columns):
        #     grid.setColumnStretch(c, 1)
            
        # 標準項目をメインレイアウトの先頭側に追加（既存の上段横並びより上）
        r_layout.addWidget(standard_group)
        
        # 上段の横並びレイアウト
        top_layout = QHBoxLayout()

        # 左側の縦並びレイアウト
        left_layout = QVBoxLayout()

        # Radio buttons group 1
        rb_group1 = QGroupBox("出願人/権利者")
        rb_layout1 = QVBoxLayout(rb_group1)
        self.rb_name1 = QRadioButton("通常：[譲受人 - 標準化] > [譲受人/出願人] > [譲受人 - DWPI]")
        self.rb_name2 = QRadioButton("「譲受人-米国-最新」 > 「米国再譲渡-譲受人-最新」 をさらに優先")
        self.rb_name1.setChecked(True)
        rb_layout1.addWidget(self.rb_name1)
        rb_layout1.addWidget(self.rb_name2)

        # Radio button group 2 
        rb_group2 = QGroupBox("タイトル")
        rb_layout2 = QVBoxLayout(rb_group2)
        self.rb_title1 = QRadioButton("タイトル(英語)")
        self.rb_title2 = QRadioButton("タイトル(日本語優先)")
        self.rb_title1.setChecked(True)
        rb_layout2.addWidget(self.rb_title1)
        rb_layout2.addWidget(self.rb_title2)
        
        # 左側に追加（縦並び）
        left_layout.addWidget(rb_group1)
        left_layout.addWidget(rb_group2)

        # Checkboxes
        cb_group3 = QGroupBox("オプション")
        layout3 = QVBoxLayout(cb_group3)
        self.cb_claim1 = QCheckBox("請求項1")
        self.cb_ind_claims = QCheckBox("独立請求項")
        self.cb_abstract_en = QCheckBox("抄録(オリジナル)")
        self.cb_abstract_dwpi = QCheckBox("抄録(DWPI)")
        self.cb_dsi = QCheckBox("DSI")
        layout3.addWidget(self.cb_claim1)
        layout3.addWidget(self.cb_ind_claims)
        layout3.addWidget(self.cb_abstract_en)
        layout3.addWidget(self.cb_abstract_dwpi)
        layout3.addWidget(self.cb_dsi)

        # 横並びに追加
        top_layout.addLayout(left_layout)  # 左側（rb_group1 + rb_group2）
        top_layout.addWidget(cb_group3)    # 右側（cb_group3）

        # 上段をメインレイアウトに追加
        r_layout.addLayout(top_layout)

        # Retrieve button
        self.retrieval_button = QPushButton("Retrieve")
        r_layout.addWidget(self.retrieval_button, alignment=Qt.AlignRight)

        # ここで Retrieval タブ下に結果表示用のテーブルを追加
        self.retrieval_table = QTableView()
        self.model_retrieval = PandasModel(pd.DataFrame())
        self.retrieval_table.setModel(self.model_retrieval)
        # テーブルをタブの下に追加（ウィンドウの残り縦幅をすべて使う）
        self.retrieval_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        r_layout.addWidget(self.retrieval_table, 1)

        # r_layout.addStretch(1)  # 不要（テーブルが残り領域を占有する）

        self.tabs.addTab(self.retrieval_tab, "Retrieval")

        self.layout.addWidget(self.tabs)
        self._controller = None

    def set_controller(self, controller):
        self._controller = controller
        # Connect retrieval button if controller provides a handler
        if hasattr(controller, "on_retrieve"):
            self.retrieval_button.clicked.connect(controller.on_retrieve)

    def get_file_path(self):
        options = QFileDialog.Options()
        file_name, _ = QFileDialog.getOpenFileName(
            self, "Open Excel File", "", "Excel Files (*.xlsx; *.xls; *.xlsm)", options=options
        )
        return file_name

    def get_retrieval_options(self) -> dict:
        """
        Returns a dict with selected radio and checkboxes, e.g.
        {'name_source': 'name1'|'name2', 'claim1': bool, 'abstract_en': bool, 'dsi': bool, 'output': 'view'|'csv'}
        """
        name_source = "name1" if self.rb_name1.isChecked() else "name2"
        output = "title1" if self.rb_title1.isChecked() else "title2"
        return {
            "name_source": name_source,
            "claim1": self.cb_claim1.isChecked(),
            "ind_claims": self.cb_ind_claims.isChecked(),
            "abstract_en": self.cb_abstract_en.isChecked(),
            "abstract_dwpi": self.cb_abstract_dwpi.isChecked(),
            "dsi": self.cb_dsi.isChecked(),
            "output": output,
        }

    def update_ui(self, df: pd.DataFrame, filtered: pd.DataFrame = None, header_row=None, missing_cols=None):
        msg = f"Loaded: {len(df)} rows x {len(df.columns)} cols"
        if header_row is not None:
            msg += f" (header row: {header_row})"
        if missing_cols:
            msg += f" — missing columns: {', '.join(missing_cols)}"
        self.info_label.setText(msg)

        # All Data 表示
        self.model_all.setDataFrame(df)

        # Relevant タブ表示（filtered が None の場合は空表示）
        if filtered is None:
            self.model_relevant.setDataFrame(pd.DataFrame())
            rel_text = "Relevant"
        else:
            self.model_relevant.setDataFrame(filtered)
            rel_text = f"Relevant ({len(filtered)} rows x {len(filtered.columns)} cols)"

        # タブタイトルを更新
        idx = self.tabs.indexOf(self.table_relevant)
        if idx != -1:
            self.tabs.setTabText(idx, rel_text)

    def show_error(self, message: str):
        self.info_label.setText(f"Error: {message}")
        self.model_all.setDataFrame(pd.DataFrame())
        self.model_relevant.setDataFrame(pd.DataFrame())

# アジア言語の文字を検出する正規表現（漢字/ひらがな/カタカナ/ハングル）
_ASIAN_RE = re.compile(
    r'['
    r'\u2E80-\u2EFF'        # CJK Radicals Supplement
    r'\u3000-\u303F'        # CJK Symbols and Punctuation
    r'\u31C0-\u31EF'        # CJK Strokes
    r'\u3400-\u4DBF'        # CJK Unified Ideographs Extension A
    r'\u4E00-\u9FFF'        # CJK Unified Ideographs
    r'\uF900-\uFAFF'        # CJK Compatibility Ideographs
    r'\U00020000-\U0002A6DF' # CJK Ext B
    r'\U0002A700-\U0002B73F' # CJK Ext C
    r'\U0002B740-\U0002B81F' # CJK Ext D
    r'\U0002B820-\U0002CEAF' # CJK Ext E
    r'\U0002CEB0-\U0002EBEF' # CJK Ext F
    r'\U00030000-\U0003134F' # CJK Ext G
    r'\U00031350-\U000323AF' # CJK Ext H
    r'\u3040-\u309F'        # Hiragana
    r'\u30A0-\u30FF'        # Katakana
    r'\u31F0-\u31FF'        # Katakana Phonetic Extensions
    r'\uFF66-\uFF9F'        # Halfwidth Katakana
    r'\u1100-\u11FF'        # Hangul Jamo
    r'\u3130-\u318F'        # Hangul Compatibility Jamo
    r'\uA960-\uA97F'        # Hangul Jamo Extended-A
    r'\uAC00-\uD7AF'        # Hangul Syllables
    r'\uD7B0-\uD7FF'        # Hangul Jamo Extended-B
    r']'
)

# ラテン文字（ASCII + 一部拡張ラテン）を検出する正規表現
_LATIN_PRESENT_RE = re.compile(r'[A-Za-z\u00C0-\u024F]')

def extract_english_names(cell: object) -> str:
    """
    セル内を '|' で分割し、各パートの最初の','以降を削除。
    アジア言語文字を含まないかつラテン文字を含むパートのみ残して " | " で結合して返す。
    """
    if pd.isna(cell):
        return ""
    s = str(cell)
    parts = re.split(r'\s*\|\s*', s)
    processed = []
    for p in parts:
        # 最初のカンマ以降を削除
        p0 = re.sub(r',.*$', '', p).strip()
        # 末尾のピリオドだけ取り除きたい場合は以下を追加（任意）
        p0 = re.sub(r'\.$', '', p0).strip()
        if not p0:
            continue
        # アジア文字を含むものは除外
        if _ASIAN_RE.search(p0):
            continue
        # ラテン文字が1文字も含まれていなければ除外（記号列やキリル等を除外）
        if not _LATIN_PRESENT_RE.search(p0):
            continue
        processed.append(p0)
    return " | ".join(processed)

class ApiWorker(QThread):
    """
    非同期で Clarivate Patents Search API を呼ぶ簡易ワーカー。
    finished.emit(json_result or None, error_message or None)
    """
    finished = Signal(object, object)

    def __init__(self, api_key: str, pub_numbers: list[str], limit: int = 100, offset: int = 0, fields: list = None, parent=None):
        # parent を渡して QThread オブジェクトのライフサイクルを Qt に任せる
        super().__init__(parent)
        self.api_key = api_key
        self.pub_numbers = pub_numbers
        self.limit = limit
        self.offset = offset
        self.fields = fields

    def run(self):
        API_URL = "https://api.clarivate.com/patents/search/"
        # API_URL = "https://api.clarivate.com/records_request_patent"
        headers = {
            "accept": "application/json",
            "X-ApiKey": self.api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "QUERY": [
                {
                    "ALG": "BASIC",
                    "FIELD": "PUBLICATION_NUMBER",
                    "OP": "IN",
                    "VALUE": self.pub_numbers,
                }
            ],
            "LIMIT": self.limit,
            "OFFSET": self.offset,
        }
        if self.fields:
            payload["FIELDS"] = self.fields

        try:
            r = requests.post(API_URL, headers=headers, json=payload, timeout=30)
            r.raise_for_status()
            js = r.json()
            self.finished.emit(js, None)
        except Exception as e:
            err = str(e)
            try:
                resp_text = getattr(e, 'response').text
                err += f" | response: {resp_text}"
            except Exception:
                pass
            self.finished.emit(None, err)

class MainController:
    def __init__(self, view: MainView):
        self.view = view
        self.view.set_controller(self)
        self.view.load_button.clicked.connect(self.load_excel_file)
        self.view.retrieval_button.clicked.connect(self.on_retrieve)

        # 抽出後に残す列（順序をこの通りにする）
        self.desired_columns = [
            "DWPI アクセッション番号",
            "公報番号",
            "PDF コピー",
            "譲受人/出願人",
            "タイトル (英語)",
            "出願番号",
            "出願日",
            "公報発行日",
            "DWPI ファミリーメンバー",
        ]
        self._last_fields = None

    def load_excel_file(self):
        file_path = self.view.get_file_path()
        if not file_path:
            return

        reader = ExcelReader()
        df = reader.read(file_path)
        if df is None:
            self.view.show_error("Failed to read the Excel file.")
            return

        # All Data タブに表示する df は加工（出願人/権利者 列の英語名抽出）したコピーを使う
        df_all = df.copy()

        # 対象となる可能性のある列名一覧（存在する最初の列を処理）
        name_candidates = ["出願人/権利者", "譲受人/出願人", "出願人"]
        target_name_col = next((c for c in name_candidates if c in df_all.columns), None)
        if target_name_col:
            df_all[target_name_col] = df_all[target_name_col].apply(extract_english_names)

        # "JUDGMENT" または "JUDGEMENT" 列を大文字小文字を無視して探す
        judgment_col = None
        possible_names = {"JUDGMENT", "JUDGEMENT"}
        for col in df.columns:
            if str(col).strip().upper() in possible_names:
                judgment_col = col
                break

        if judgment_col is None:
            # JUDGMENT/JUDGEMENT 列が無ければ全データをそのまま表示（加工済み df_all）、Relevant タブは空にして info に通知
            self.view.update_ui(df_all, filtered=pd.DataFrame(), header_row=reader.header_row, missing_cols=["JUDGMENT / JUDGEMENT"])
            return

        # "relevant" のみ抽出（前後空白・大文字小文字を無視）
        filtered = df[df[judgment_col].astype(str).str.strip().str.lower() == "relevant"]

        # 指定列のみを残す（存在する列のみにする）。順序は desired_columns に従う
        cols_present = [c for c in self.desired_columns if c in filtered.columns]
        missing = [c for c in self.desired_columns if c not in filtered.columns]

        # copy() してから変更することで SettingWithCopyWarning を回避
        selected = filtered[cols_present].copy() if cols_present else pd.DataFrame()

        # 出願人列が selected にもあれば同様に英語名抽出を適用
        if target_name_col and target_name_col in selected.columns:
            selected[target_name_col] = selected[target_name_col].apply(extract_english_names)

        # 国名コード列を追加（公報番号の先頭2文字）
        if '国名コード' in selected.columns:
            selected = selected.drop(columns=['国名コード'])
        if '公報番号' in selected.columns:
            codes = selected['公報番号'].astype(str).str.strip().str[:2].fillna('')
        else:
            codes = pd.Series([''] * len(selected), index=selected.index)
        selected.insert(0, '国名コード', codes)

        # UI 更新（All Dataは加工済み df_all、Relevantタブには selected を表示）
        self.view.update_ui(df_all, filtered=selected, header_row=reader.header_row, missing_cols=missing if missing else None)
    def on_retrieve(self):
        """
        Retrieve ボタン押下時。Relevant タブに表示されている（抽出済み）データの
        公報番号列を取得して API を呼ぶ。APIキーは環境変数 IP_DATA_API を使い、
        なければ入力ダイアログで取得して環境変数に保存するか一時使用する。
        結果は info_label に要約表示し、もし JSON 配列が返れば All Data タブに表示する。
        """
        # 現在の relevant データフレームを取得
        df = getattr(self.view.model_relevant, "_df", None)
        if df is None or df.empty:
            self.view.show_error("Relevant タブにデータがありません。まずファイルを読み込み、relevant を抽出してください。")
            return

        # 公報番号列候補
        pubcols = ["公報番号", "PUBLICATION_NUMBER", "PUBLICATION NR", "PUBLIC_NR"]
        pubcol = next((c for c in df.columns if c in pubcols), None)
        if pubcol is None:
            self.view.show_error("公報番号列が見つかりません。Relevant データに '公報番号' 列が必要です。")
            return

        pub_numbers = [str(v).strip() for v in df[pubcol].dropna().astype(str).unique().tolist()]
        if not pub_numbers:
            self.view.show_error("公報番号が見つかりません。")
            return

        # APIキーを取得（環境変数または入力）
        api_key = os.environ.get("IP_DATA_API", "").strip()
        if not api_key:
            from PySide6.QtWidgets import QInputDialog, QMessageBox
            key, ok = QInputDialog.getText(self.view, "APIキー入力", "Clarivate API Key (IP_DATA_API):")
            if not ok or not key.strip():
                QMessageBox.warning(self.view, "APIキー未指定", "APIキーが指定されていないため処理を中止します。")
                return
            api_key = key.strip()
            # 保存するか確認
            save = QMessageBox.question(self.view, "保存確認", "入力された API キーを環境変数 IP_DATA_API に保存しますか？\n(Windows の setx を利用)", QMessageBox.Yes | QMessageBox.No)
            if save == QMessageBox.Yes:
                try:
                    import subprocess
                    subprocess.run(["setx", "IP_DATA_API", api_key], check=True, shell=False)
                    os.environ["IP_DATA_API"] = api_key
                    self.view.info_label.setText("APIキーを環境変数に保存しました。")
                except Exception:
                    # 保存失敗でも処理は続行
                    self.view.info_label.setText("APIキーは保存されませんでしたが、取得は行います。")

        # 起動前 UI 更新
        self.view.retrieval_button.setEnabled(False)
        self.view.info_label.setText(f"API 呼び出し中... {len(pub_numbers)} 公報番号を送信します")

        # fields は既定で None（API デフォルト）だが、必要であれば view のオプションで指定できる
        fields = None

        # fields を指定して API に問い合わせ（要求フィールド）14個までしか指定できないようだ
        fields = ["DWPI_ACCESSION_NUMBER", "PUBLICATION_NUMBER", "PUBLICATION_DATE", 
                #  "PATENT_TYPE", "PUBLICATION_TYPE", "PUBLICATION_LANGUAGE", 
                  "DWPI_TITLE", 
                  "DWPI_ASSIGNEE_NAME", "ASSIGNEE_CURRENT_US", "ULTIMATE_PARENT", #, "REPRESENTATIVE_NAME" 
                  "APPLICATION_NUMBER", "APPLICATION_DATE", 
                  "CPC_CURRENT", "DSI_STRENGTH_INDEX", "DWPI_FAMILY_MEMBER"
                #   "DWPI_FAMILY_STATUS",
                # "INVENTORS.STATE",
                #   "GUID"
                  ]
        self._last_fields = fields

        # pass parent so Qt owns the thread object (helps clean shutdown)
        self._api_worker = ApiWorker(api_key=api_key, pub_numbers=pub_numbers, limit=len(pub_numbers), fields=fields, parent=self.view)
        self._api_worker.finished.connect(self._on_api_finished)
        self._api_worker.start()

    def _on_api_finished(self, js, err):
        self.view.retrieval_button.setEnabled(True)
        if err:
            self.view.show_error(f"API エラー: {err}")
            # ensure we don't keep stale worker ref
            self._api_worker = None
            return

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

        # 取得結果を Retrieval タブ下のテーブルに表示
        if rows:
            try:
                # Block signals during large update
                self.view.model_retrieval.blockSignals(True)
                
                df_rows = pd.DataFrame(rows)
                if getattr(self, "_last_fields", None):
                    cols = [c for c in self._last_fields if c in df_rows.columns]
                    df_show = df_rows[cols] if cols else df_rows
                else:
                    df_show = df_rows
                self.view.model_retrieval.setDataFrame(df_show)
                
                # Unblock signals
                self.view.model_retrieval.blockSignals(False)
                
                self.view.info_label.setText(f"取得完了: {len(df_show)} レコードを Retrieval タブに表示しました。")
            except Exception as e:
                self.view.model_retrieval.blockSignals(False)
                self.view.info_label.setText(f"取得完了: {len(rows)} レコード（JSON）")
        else:
            self.view.model_retrieval.setDataFrame(pd.DataFrame())
            self.view.info_label.setText("取得完了（データは配列ではありませんでした）。")

        # worker finished -> clear ref and wait a bit to ensure thread cleanup
        try:
            if getattr(self, "_api_worker", None):
                self._api_worker.wait(1000)
        except Exception:
            pass
        self._api_worker = None

    def shutdown(self):
        """アプリ終了前にバックグラウンドスレッドを待つ（aboutToQuit に接続して呼ぶ）。"""
        worker = getattr(self, "_api_worker", None)
        if worker and worker.isRunning():
            try:
                # 少し待ってみる（強制終了は行わない）
                worker.wait(3000)
            except Exception:
                pass

class ExcelReaderApp:
    def __init__(self):
        self.controller = None
        self.view = None

    def run(self):
        self.setup()
        self.view.show()

    def setup(self):
        # View と Controller を組み立てる
        self.view = MainView()
        self.controller = MainController(self.view)
        self.view.set_controller(self.controller)
        # アプリ終了時にコントローラの shutdown を呼んでスレッドを待つ
        try:
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.controller.shutdown)
        except Exception:
            pass