# -*- coding: utf-8 -*-
"""
Streamlit フロントエンド
  - Excel / CSV を読み込み、"公報番号" または "Publication Number" 列を
    PUBLICATION_NUMBER のキーとして Clarivate Patents API に問い合わせる
  - 結果を画面に表示し、CSV ダウンロードボタンを提供する
"""

import io
import os
import sys
import re
import importlib.util
import streamlit as st
import pandas as pd

# ================================================================
# test-get-some-values.py の処理関数を再利用
# (ファイル名にハイフンが含まれるため importlib 経由でロード)
# ================================================================
_here = os.path.dirname(os.path.abspath(__file__))
_mod_path = os.path.join(_here, "test-get-some-values.py")
_spec = importlib.util.spec_from_file_location("test_get_some_values", _mod_path)
_mod = importlib.util.module_from_spec(_spec)
sys.modules["test_get_some_values"] = _mod
_spec.loader.exec_module(_mod)

# Pylance の reportMissingImports 回避のため、動的ロード済みモジュールから参照を束縛する
OUTPUT_FIELDS = _mod.OUTPUT_FIELDS
API_KEY_ENV = _mod.API_KEY_ENV
FIELDS_REQ_LIGHT = _mod.FIELDS_REQ_LIGHT
FIELDS_REQ_HEAVY = _mod.FIELDS_REQ_HEAVY
fetch_by_in = _mod.fetch_by_in
aggregate_docs = _mod.aggregate_docs
merge_heavy_fields = _mod.merge_heavy_fields
fetch_claims_by_guid = _mod.fetch_claims_by_guid
fetch_abstracts_by_guid = _mod.fetch_abstracts_by_guid
build_appnum_to_pub_map = _mod.build_appnum_to_pub_map
build_acc_to_dwpi_family_map = _mod.build_acc_to_dwpi_family_map
build_output_rows = _mod.build_output_rows
normalize_claim_text = _mod.normalize_claim_text
from collections import OrderedDict


# Clarivate 検索に投げる PUBLICATION_NUMBER の簡易バリデーション
_PUBNUM_RE = re.compile(r"^[A-Z]{2}[0-9A-Z]+$")


def _extract_publication_numbers(series: pd.Series) -> tuple[list[str], list[str]]:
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

            if s and _PUBNUM_RE.fullmatch(s):
                valid.append(s)
            else:
                invalid.append(s0)

    # 順序保持で重複除去
    valid = list(OrderedDict.fromkeys(valid))
    invalid = list(OrderedDict.fromkeys(invalid))
    return valid, invalid


# ================================================================
# ページ設定
# ================================================================
st.set_page_config(
    page_title="Patent List Creator",
    page_icon="📄",
    layout="wide",
)
st.title("📄 Patent List Creator")


# ================================================================
# ① API キー入力
# ================================================================
st.sidebar.header("設定")
api_key_input = st.sidebar.text_input(
    "API Key",
    value=os.environ.get(API_KEY_ENV, ""),
    type="password",
    help=f"環境変数 {API_KEY_ENV} の値が自動入力されます",
)


# ================================================================
# ② ファイルアップロード
# ================================================================
st.header("1. ファイルを選択")
uploaded = st.file_uploader(
    "Excel (.xlsx / .xlsm) または CSV (.csv) をアップロード",
    type=["xlsx", "xlsm", "csv"],
)

pub_numbers: list[str] = []

if uploaded is not None:
    try:
        if uploaded.name.endswith(".csv"):
            df_in = pd.read_csv(uploaded, dtype=str)
        else:
            df_in = pd.read_excel(uploaded, dtype=str)

        # 列名を正規化（前後空白除去・大文字化して比較）
        col_map = {c.strip(): c for c in df_in.columns}
        norm_cols = {k.upper(): v for k, v in col_map.items()}

        target_col = None
        for candidate in ("公報番号", "PUBLICATION NUMBER", "PUBLICATION_NUMBER"):
            if candidate.upper() in norm_cols:
                target_col = norm_cols[candidate.upper()]
                break

        judgment_col = None
        for candidate in ("JUDGMENT", "JUDGEMENT"):
            if candidate in norm_cols:
                judgment_col = norm_cols[candidate]
                break

        if target_col is None:
            st.error(
                "「公報番号」または「Publication Number」列が見つかりません。"
                f"見つかった列: {list(df_in.columns)}"
            )
        else:
            source_df = df_in
            if judgment_col is not None:
                judgment_mask = (
                    source_df[judgment_col]
                    .fillna("")
                    .astype(str)
                    .str.strip()
                    .str.lower()
                    .eq("relevant")
                )
                filtered_count = int(judgment_mask.sum())
                total_count = len(source_df)
                source_df = source_df[judgment_mask].copy()
                st.info(
                    f"列「{judgment_col}」で relevant の行のみ抽出: "
                    f"{filtered_count}/{total_count} 行"
                )
                if filtered_count == 0:
                    st.warning("relevant の行が0件のため、API照会対象がありません。")
            else:
                st.info("JUDGMENT/JUDGEMENT 列がないため、全行を対象にします。")

            pub_numbers, invalid_samples = _extract_publication_numbers(source_df[target_col])
            st.success(
                f"列「{target_col}」から {len(pub_numbers)} 件の公報番号を読み込みました"
            )
            with st.expander("読み込んだ公報番号（先頭20件）"):
                st.write(pub_numbers[:20])
            if invalid_samples:
                st.warning(
                    f"形式不正の値を {len(invalid_samples)} 件スキップしました。"
                    "（先頭20件を表示）"
                )
                with st.expander("スキップした値（先頭20件）"):
                    st.write(invalid_samples[:20])

    except Exception as e:
        st.error(f"ファイルの読み込みに失敗しました: {e}")


# ================================================================
# ③ 実行ボタン
# ================================================================
st.header("2. 実行")
run_btn = st.button(
    "API 照会を開始",
    disabled=(not pub_numbers or not api_key_input),
    type="primary",
)

if not api_key_input:
    st.warning("API Key を入力してください（サイドバー）")
elif not pub_numbers:
    st.info("ファイルをアップロードして公報番号を読み込んでください")


# ================================================================
# ④ 処理実行
# ================================================================
def run_pipeline(pub_numbers: list[str], api_key: str) -> list[dict]:
    """test-get-some-values.py の main() 相当処理"""
    progress = st.progress(0, text="Phase 1: 公報番号で検索中...")

    # Phase 1
    docs = fetch_by_in("PUBLICATION_NUMBER", pub_numbers, FIELDS_REQ_LIGHT, api_key)
    progress.progress(15, text=f"Phase 1 完了: {len(docs)} 件取得")

    # Phase 2
    merged_docs = aggregate_docs(docs)
    progress.progress(20, text=f"Phase 2 完了: {len(merged_docs)} 件に集約")

    # Phase 2.5 HEAVY
    pubs = list(OrderedDict.fromkeys(
        str(d.get("PUBLICATION_NUMBER", "")).strip()
        for d in merged_docs
        if str(d.get("PUBLICATION_NUMBER", "")).strip()
    ))
    if pubs:
        progress.progress(25, text="Phase 2.5: 詳細フィールド取得中...")
        heavy_docs = fetch_by_in("PUBLICATION_NUMBER", pubs, FIELDS_REQ_HEAVY, api_key)
        merge_heavy_fields(merged_docs, heavy_docs)
    progress.progress(40, text="Phase 2.5 完了")

    # Phase 2.6 Claims
    guids = list(OrderedDict.fromkeys(
        str(d.get("GUID", "")).strip()
        for d in merged_docs
        if str(d.get("GUID", "")).strip()
    ))
    if guids:
        progress.progress(45, text=f"Phase 2.6: クレーム取得中 ({len(guids)} 件)...")
        claims_map = fetch_claims_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            rec = claims_map.get(g)
            if rec:
                d["_CLAIMS"]              = normalize_claim_text(rec.get("CLAIMS", ""))
                d["_INDEPENDENT_CLAIMS"]  = normalize_claim_text(rec.get("INDEPENDENT_CLAIMS", ""))
                d["_FIRST_CLAIM"]         = normalize_claim_text(rec.get("FIRST_CLAIM", ""))
    progress.progress(65, text="Phase 2.6 完了")

    # Phase 2.7 Abstracts
    if guids:
        progress.progress(66, text="Phase 2.7: DWPI 抄録取得中...")
        abstract_map = fetch_abstracts_by_guid(guids, api_key)
        for d in merged_docs:
            g = str(d.get("GUID", "")).strip()
            rec = abstract_map.get(g)
            if rec:
                d["_ABST_NOVELTY"]   = rec.get("NOVELTY", "")
                d["_ABST_ADVANTAGE"] = rec.get("ADVANTAGE", "")
                d["_ABST_USE"]       = rec.get("USE", "")
    progress.progress(75, text="Phase 2.7 完了")

    # Phase 3 Application Number map
    progress.progress(76, text="Phase 3: 出願番号マップ構築中...")
    app_numbers = list(OrderedDict.fromkeys(
        str(d.get("APPLICATION_NUMBER", "")).strip()
        for d in merged_docs
        if str(d.get("APPLICATION_NUMBER", "")).strip()
    ))
    app_map = build_appnum_to_pub_map(app_numbers, api_key)
    progress.progress(88, text="Phase 3 完了")

    # Phase 3.5 DWPI family
    progress.progress(89, text="Phase 3.5: DWPIファミリー取得中...")
    acc_list = list(OrderedDict.fromkeys(
        str(d.get("DWPI_ACCESSION_NUMBER", "")).strip()
        for d in merged_docs
        if str(d.get("DWPI_ACCESSION_NUMBER", "")).strip()
    ))
    fam_map = build_acc_to_dwpi_family_map(acc_list, api_key)
    progress.progress(97, text="Phase 3.5 完了")

    # Phase 4 Build output rows
    rows = build_output_rows(merged_docs, app_map, fam_map)
    progress.progress(100, text=f"完了: {len(rows)} 行を生成しました")
    return rows


if run_btn and pub_numbers and api_key_input:
    try:
        with st.spinner("処理中..."):
            rows = run_pipeline(pub_numbers, api_key_input)

        st.session_state["result_rows"] = rows
        st.success(f"✅ 処理完了: {len(rows)} 行")

    except Exception as e:
        st.error(f"エラーが発生しました: {e}")
        st.exception(e)


# ================================================================
# ⑤ 結果表示・ダウンロード
# ================================================================
if "result_rows" in st.session_state:
    rows = st.session_state["result_rows"]

    st.header("3. 結果")

    df_out = pd.DataFrame(rows, columns=OUTPUT_FIELDS)

    # 表示（改行を含む列は省略表示のため先頭200文字に絞る）
    preview_cols = [c for c in OUTPUT_FIELDS if c not in ("全請求項（英語）", "独立請求項（英語）", "DWPIファミリーメンバー")]
    st.dataframe(df_out[preview_cols], width='stretch', height=420) #use_container_width=True

    # ---- CSV ダウンロード ----
    csv_buf = io.StringIO()
    df_out.to_csv(csv_buf, index=False, encoding="utf-8-sig")
    st.download_button(
        label="⬇️ CSV ダウンロード",
        data=csv_buf.getvalue().encode("utf-8-sig"),
        file_name="result.csv",
        mime="text/csv",
    )

    # ---- Excel ダウンロード ----
    xlsx_buf = io.BytesIO()
    with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
        df_out.to_excel(writer, index=False, sheet_name="結果")
    st.download_button(
        label="⬇️ Excel ダウンロード",
        data=xlsx_buf.getvalue(),
        file_name="result.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
