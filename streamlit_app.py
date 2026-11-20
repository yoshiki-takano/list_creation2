# -*- coding: utf-8 -*-
"""
Streamlit フロントエンド
  - Excel / CSV を読み込み、"公報番号" または "Publication Number" 列を
    PUBLICATION_NUMBER のキーとして Clarivate Patents API に問い合わせる
  - 結果を画面に表示し、Excel / CSV ダウンロードボタンを提供する
"""

import hashlib
import io
import logging
import os
import tempfile
import time

import pandas as pd
import streamlit as st
from streamlit import column_config

import extract_pub_links_from_excel
import jp_substitution
import patent_core
import patent_links
from constants import (
    COLUMN_WIDTHS,
    DEFAULT_FAMILY_COUNTRIES,
    DISABLED_OPTIONAL_FIELDS,
    FIELD_ORDER_DISPLAY,
    INPUT_FIELD_CANDIDATES,
    LINK_FIELDS,
    OPTIONAL_CHECKBOX_LABELS,
    OPTIONAL_FIELD_DEFAULTS,
    REQUIRED_FIELDS_DISPLAY,
    build_family_output_labels,
    family_country_options_for_publication_numbers,
    normalize_family_countries,
    to_output_field,
    ui_label_with_marker,
)
from excel_export import build_xlsx_bytes
from pipeline import (
    apply_input_overrides,
    build_input_record_map,
    compute_api_target_fields,
    resolve_input_columns,
    run_pipeline,
    supplement_dsi_for_rows,
    supplement_jp_registered_author_abstracts,
)
from text_utils import extract_publication_numbers, norm_col_name

logger = logging.getLogger(__name__)

OUTPUT_FIELDS = patent_core.OUTPUT_FIELDS
API_KEY_ENV = patent_core.API_KEY_ENV


# ================================================================
# 入力ファイルの読み込み
# ================================================================
def _extract_links_from_excel_bytes(
    file_bytes: bytes,
    file_name: str,
    source_df: pd.DataFrame,
    publication_col: str,
) -> tuple[dict[str, str], dict[str, str]]:
    """入力Excelから公報番号リンクとPDFリンクを抽出し pub->url へ変換する。

    PDFリンクはセルではなく画像オブジェクトに埋め込まれている場合がある。
    """
    name_lower = str(file_name or "").lower()
    if not (name_lower.endswith(".xlsx") or name_lower.endswith(".xlsm")):
        return {}, {}

    if publication_col not in source_df.columns:
        return {}, {}

    allowed_pubnums, _ = extract_publication_numbers(source_df[publication_col])
    allowed_set = set(allowed_pubnums)
    if not allowed_set:
        return {}, {}

    suffix = ".xlsm" if name_lower.endswith(".xlsm") else ".xlsx"
    # 呼び出しごとに専用の一時フォルダを作成し、同時アクセス間でファイルが混在しないようにする。
    # ファイル名はユーザー入力を使わず固定にする。
    with tempfile.TemporaryDirectory(prefix="plc_") as tmp_dir:
        tmp_path = os.path.join(tmp_dir, f"input{suffix}")
        with open(tmp_path, "wb") as f:
            f.write(file_bytes)

        rows = extract_pub_links_from_excel.extract_pub_links(tmp_path, sheet_name=None, header_row=1)
        pub_map: dict[str, str] = {}
        pdf_map: dict[str, str] = {}
        for rec in rows:
            link = str(rec.get("公報番号リンク", "")).strip()
            pdf_link = str(rec.get("PDFリンク", "")).strip()
            if not link and not pdf_link:
                continue
            pubs, _ = extract_publication_numbers(pd.Series([rec.get("公報番号", "")]))
            for p in pubs:
                if p not in allowed_set:
                    continue
                if link and p not in pub_map:
                    pub_map[p] = link
                if pdf_link and p not in pdf_map:
                    pdf_map[p] = pdf_link
        return pub_map, pdf_map


def _apply_pdf_links_to_df(
    df: pd.DataFrame, publication_col: str, pdf_link_map: dict[str, str]
) -> pd.DataFrame:
    """抽出したPDFリンクを入力DataFrameのPDFリンク列へ書き戻す。"""
    if not pdf_link_map:
        return df

    candidates = INPUT_FIELD_CANDIDATES.get("PDFリンク", ["PDFリンク"])
    norm_idx = {norm_col_name(c): c for c in df.columns}
    pdf_col = None
    for cand in candidates:
        actual = norm_idx.get(norm_col_name(cand))
        if actual:
            pdf_col = actual
            break
    if pdf_col is None:
        pdf_col = "PDFリンク"

    def _lookup(value) -> str:
        pubs, _ = extract_publication_numbers(pd.Series([value]))
        for p in pubs:
            url = pdf_link_map.get(p, "")
            if url:
                return url
        return ""

    df = df.copy()
    looked_up = df[publication_col].map(_lookup)
    if pdf_col in df.columns:
        # 抽出できなかった行は入力ファイル側の既存値を保持する
        existing = df[pdf_col].fillna("").astype(str)
        df[pdf_col] = looked_up.where(looked_up != "", existing)
    else:
        df[pdf_col] = looked_up
    return df


# 全ユーザー共有のキャッシュのため、期限と件数の上限を設けてメモリ増加を抑える。
@st.cache_data(show_spinner=False, ttl=24 * 3600, max_entries=20)
def _load_input(file_bytes: bytes, file_name: str) -> dict:
    """アップロードファイルを解析する。UI描画に必要な件数等も戻り値に含める。"""
    result: dict = {
        "df": pd.DataFrame(),
        "columns": [],
        "target_col": None,
        "judgment_col": None,
        "pub_numbers": [],
        "all_pub_numbers": [],
        "invalid_samples": [],
        "pub_link_map": {},
        "pdf_link_map": {},
        "total_count": 0,
        "filtered_count": 0,
        "link_error": "",
        "load_error": "",
    }

    try:
        name_lower = str(file_name or "").lower()
        buf = io.BytesIO(file_bytes)
        if name_lower.endswith(".csv"):
            df_in = pd.read_csv(buf, dtype=str)
        else:
            df_in = pd.read_excel(buf, dtype=str)
    except Exception as e:
        result["load_error"] = str(e)
        return result

    result["columns"] = list(df_in.columns)

    try:
        # 列名を正規化（前後空白除去・大文字化して比較）
        col_map = {c.strip(): c for c in df_in.columns}
        norm_cols = {k.upper(): v for k, v in col_map.items()}

        for candidate in ("公報番号", "PUBLICATION NUMBER", "PUBLICATION_NUMBER"):
            if candidate.upper() in norm_cols:
                result["target_col"] = norm_cols[candidate.upper()]
                break

        for candidate in ("JUDGMENT", "JUDGEMENT", "判定", "判断"):
            if candidate in norm_cols:
                result["judgment_col"] = norm_cols[candidate]
                break

        target_col = result["target_col"]
        if target_col is None:
            return result

        source_df = df_in
        result["total_count"] = len(source_df)
        all_pub_numbers, _ = extract_publication_numbers(source_df[target_col])
        result["all_pub_numbers"] = all_pub_numbers
        judgment_col = result["judgment_col"]
        if judgment_col is not None:
            judgment_mask = (
                source_df[judgment_col]
                .fillna("")
                .astype(str)
                .str.strip()
                .str.lower()
                .eq("relevant")
            )
            result["filtered_count"] = int(judgment_mask.sum())
            source_df = source_df[judgment_mask].copy()

        pub_numbers, invalid_samples = extract_publication_numbers(source_df[target_col])
        result["df"] = source_df
        result["pub_numbers"] = pub_numbers
        result["invalid_samples"] = invalid_samples
    except Exception as e:
        result["load_error"] = str(e)
        return result

    try:
        pub_link_map, pdf_link_map = _extract_links_from_excel_bytes(
            file_bytes, file_name, source_df, target_col
        )
        result["pub_link_map"] = pub_link_map
        result["pdf_link_map"] = pdf_link_map
        if pdf_link_map:
            result["df"] = _apply_pdf_links_to_df(result["df"], target_col, pdf_link_map)
    except Exception as e:
        result["pub_link_map"] = {}
        result["pdf_link_map"] = {}
        result["link_error"] = str(e)

    return result


def _get_export_bytes(
    df_out: pd.DataFrame,
    input_pub_link_map: dict,
    col_widths: dict,
) -> tuple[bytes, bytes]:
    """Excel/CSV のバイト列を session_state にメモ化して返す。

    再実行のたびに画像埋め込みと zip 再圧縮が走るのを避ける。
    """
    csv_text = df_out.to_csv(index=False)
    digest = hashlib.sha256()
    digest.update(csv_text.encode("utf-8"))
    digest.update(repr(sorted(input_pub_link_map.items())).encode("utf-8"))
    digest.update(repr(list(df_out.columns)).encode("utf-8"))
    key = digest.hexdigest()

    cached = st.session_state.get("_export_cache")
    if isinstance(cached, tuple) and len(cached) == 3 and cached[0] == key:
        return cached[1], cached[2]

    xlsx_bytes = build_xlsx_bytes(df_out, input_pub_link_map, col_widths)
    csv_bytes = csv_text.encode("utf-8-sig")
    st.session_state["_export_cache"] = (key, xlsx_bytes, csv_bytes)
    return xlsx_bytes, csv_bytes


# ================================================================
# ページ設定
# ================================================================
st.set_page_config(
    page_title="Patent List Creator",
    page_icon="📄",
    layout="wide",
)

st.title("📄 納品リスト作成アプリ")


# ================================================================
# ① ファイルアップロード
# ================================================================
st.header("1. ファイルを選択")
uploaded = st.file_uploader(
    "Excel (.xlsx / .xlsm) または CSV (.csv) をアップロード",
    type=["xlsx", "xlsm", "csv"],
)

loaded = _load_input(uploaded.getvalue(), uploaded.name) if uploaded is not None else None
pub_numbers: list[str] = []
source_df = pd.DataFrame()
target_col = None
invalid_samples: list[str] = []
input_pub_link_map: dict[str, str] = {}

# アップロードが変わったら、前回ファイル由来の状態と結果を破棄する。
_current_upload_id = uploaded.file_id if uploaded is not None else None
if st.session_state.get("_upload_id") != _current_upload_id:
    for _k in (
        "result_rows",
        "selected_fields",
        "family_output_labels",
        "input_covered_fields",
        "source_df",
        "target_col",
        "input_pub_link_map",
        "_export_cache",
        "jp_sub",
    ):
        st.session_state.pop(_k, None)
    st.session_state["_upload_id"] = _current_upload_id

if loaded is not None and not loaded["load_error"] and loaded["target_col"] is not None:
    source_df = loaded["df"]
    target_col = loaded["target_col"]
    pub_numbers = loaded["pub_numbers"]
    invalid_samples = loaded["invalid_samples"]
    input_pub_link_map = loaded["pub_link_map"]


# ================================================================
# ① API キー入力
# ================================================================
st.sidebar.header("設定")
# 環境変数のキーはブラウザへ送らず、サーバー側でのみフォールバックとして使う。
_env_api_key = os.environ.get(API_KEY_ENV, "").strip()
api_key_input = st.sidebar.text_input(
    "API Key",
    value="",
    type="password",
    placeholder="サーバー設定のキーを使用" if _env_api_key else "",
    help=f"未入力の場合は、サーバーの環境変数 {API_KEY_ENV} を使用します。",
).strip() or _env_api_key


def _mask_secret(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text

family_country_options = family_country_options_for_publication_numbers(
    loaded["all_pub_numbers"] if loaded is not None else []
)
selected_family_countries = st.sidebar.multiselect(
    "有効/失効ファミリ対象国",
    options=family_country_options,
    default=DEFAULT_FAMILY_COUNTRIES,
    help=(
        "デフォルトは五庁 (JP, US, EP, CN, KR)。選択した国で有効/失効ファミリを"
        "分類します。入力ファイルに含まれる国コードも選択できます。"
    ),
)
selected_family_countries = normalize_family_countries(selected_family_countries)
if not selected_family_countries:
    st.sidebar.warning("対象国が未選択のため、デフォルト五庁を使用します。")
    selected_family_countries = DEFAULT_FAMILY_COUNTRIES.copy()

family_output_labels = build_family_output_labels(selected_family_countries)


# ================================================================
# ② ファイル内容の確認
# ================================================================
if loaded is not None:
    if loaded["load_error"]:
        st.error(f"ファイルの読み込みに失敗しました: {loaded['load_error']}")
    elif loaded["target_col"] is None:
        st.error(
            "「公報番号」または「Publication Number」列が見つかりません。"
            f"見つかった列: {loaded['columns']}"
        )
    else:
        if loaded["judgment_col"] is not None:
            st.info(
                f"列「{loaded['judgment_col']}」で relevant の行のみ抽出: "
                f"{loaded['filtered_count']}/{loaded['total_count']} 行"
            )
            if loaded["filtered_count"] == 0:
                st.warning("relevant の行が0件のため、API照会対象がありません。")
        else:
            st.info("JUDGMENT/JUDGEMENT/判定/判断 列がないため、全行を対象にします。")

        st.success(
            f"列「{target_col}」から {len(pub_numbers)} 件の公報番号を読み込みました"
        )
        if loaded["link_error"]:
            st.warning(f"公報番号リンクの抽出に失敗しました（処理は継続）: {loaded['link_error']}")

        st.session_state["source_df"] = source_df.copy()
        st.session_state["target_col"] = target_col
        st.session_state["input_pub_link_map"] = input_pub_link_map
        if input_pub_link_map:
            st.info(f"公報番号リンクを {len(input_pub_link_map)} 件抽出しました")
        if loaded["pdf_link_map"]:
            st.info(f"PDFリンクを {len(loaded['pdf_link_map'])} 件抽出しました")
        with st.expander("読み込んだ公報番号（先頭20件）"):
            st.write(pub_numbers[:20])
        if invalid_samples:
            st.warning(
                f"形式不正の値を {len(invalid_samples)} 件スキップしました。"
                "（先頭20件を表示）"
            )
            with st.expander("スキップした値（先頭20件）"):
                st.write(invalid_samples[:20])


# ================================================================
# ③ 取得項目設定
# ================================================================
st.header("2. 取得項目設定")

# チェックボックス操作のたびに再実行されないよう、設定と実行を1つのフォームにまとめる。
with st.form("field_settings"):
    selected_required_fields: list[str] = []
    with st.expander("必須項目", expanded=False):
        required_cols = st.columns(4)
        required_rows_per_col = 5
        for i, display_name in enumerate(REQUIRED_FIELDS_DISPLAY):
            col_idx = min(i // required_rows_per_col, 3)
            col = required_cols[col_idx]
            mapped_name = to_output_field(display_name)
            label_base = family_output_labels.get(mapped_name, display_name)
            label = ui_label_with_marker(mapped_name, label_base)
            key = f"req_{mapped_name}"
            checked = col.checkbox(
                label,
                value=True,
                key=key,
            )
            if checked:
                selected_required_fields.append(mapped_name)

    st.caption("オプション項目")
    optional_cols = st.columns(4)
    selected_optional_fields: list[str] = []
    optional_display_names = list(OPTIONAL_FIELD_DEFAULTS.keys())
    rows_per_col = 5
    for i, display_name in enumerate(optional_display_names):
        col_idx = min(i // rows_per_col, 3)
        col = optional_cols[col_idx]
        label_base = OPTIONAL_CHECKBOX_LABELS.get(display_name, display_name)
        label = ui_label_with_marker(display_name, label_base)
        key = f"opt_{display_name}"
        is_disabled = display_name in DISABLED_OPTIONAL_FIELDS
        checked = col.checkbox(
            label,
            value=False if is_disabled else OPTIONAL_FIELD_DEFAULTS[display_name],
            key=key,
            disabled=is_disabled,
        )
        if checked and not is_disabled:
            selected_optional_fields.append(to_output_field(display_name))

    use_input_priority = st.checkbox(
        "入力ファイルに同名列がある項目は、API値ではなく入力ファイル値を優先して使う",
        value=True,
        help="※ ON時は、入力列がある項目はAPI取得を行わず、入力値を採用します（空欄でもAPI補完しません）。",
    )

    st.subheader("3. 実行")
    run_btn = st.form_submit_button(
        "API 照会を開始",
        disabled=(not pub_numbers or not api_key_input),
        type="primary",
    )

selected_field_set = set(selected_required_fields) | set(selected_optional_fields)
selected_fields = [
    to_output_field(display_name)
    for display_name in FIELD_ORDER_DISPLAY
    if to_output_field(display_name) in selected_field_set
]

if not api_key_input:
    st.warning("API Key を入力してください（サイドバー）")
elif not pub_numbers:
    st.info("ファイルをアップロードして公報番号を読み込んでください")


# ================================================================
# ⑤ 処理実行
# ================================================================
if run_btn and pub_numbers and api_key_input:
    # 失敗時に前回結果が今回の結果として残らないよう、先に破棄する
    for _k in ("result_rows", "selected_fields", "family_output_labels", "input_covered_fields", "_export_cache", "jp_sub"):
        st.session_state.pop(_k, None)
    try:
        input_df = st.session_state.get("source_df")
        input_pub_col = st.session_state.get("target_col")
        data_fields = [f for f in selected_fields if f not in LINK_FIELDS]
        input_record_map: dict[str, dict] = {}
        resolved_input_cols: dict[str, str] = {}
        if isinstance(input_df, pd.DataFrame) and input_pub_col in input_df.columns:
            input_record_map = build_input_record_map(input_df, input_pub_col)
            resolved_input_cols = resolve_input_columns(input_df, data_fields)

        api_target_fields, input_covered_fields = compute_api_target_fields(
            selected_fields=data_fields,
            resolved_input_cols=resolved_input_cols,
            use_input_priority=use_input_priority,
        )

        with st.spinner("処理中..."):
            include_dwpi_abstract = any(
                f in api_target_fields
                for f in ["DWPI抄録（新規性）", "DWPI抄録（優位性）", "DWPI抄録（用途）"]
            )
            include_author_abstract = "抄録" in api_target_fields
            include_claims = any(
                f in api_target_fields
                for f in ["請求項1", "独立請求項", "全請求項"]
            )
            rows = run_pipeline(
                pub_numbers,
                api_key_input,
                include_dwpi_abstract,
                include_author_abstract,
                include_claims=include_claims,
                family_countries=selected_family_countries,
                api_target_fields=api_target_fields,
            )

        if input_record_map:
            rows = apply_input_overrides(
                rows=rows,
                input_record_map=input_record_map,
                resolved_input_cols=resolved_input_cols,
                target_fields=data_fields,
                use_input_priority=use_input_priority,
            )

        # 最終安全網: 出力行で DSI index が空のものを再補完
        if "DSI index" in api_target_fields:
            supplement_dsi_for_rows(rows, api_key_input)
        if include_author_abstract:
            supplement_jp_registered_author_abstracts(rows, api_key_input)

        st.session_state["result_rows"] = rows
        st.session_state["selected_fields"] = selected_fields
        st.session_state["family_output_labels"] = family_output_labels
        st.session_state["input_covered_fields"] = (
            sorted(input_covered_fields) if use_input_priority else []
        )
        st.success(f"✅ 処理完了: {len(rows)} 行")

    except Exception as e:
        logger.exception("パイプライン実行中にエラーが発生しました")
        st.error(f"エラーが発生しました: {_mask_secret(str(e), api_key_input)}")


# ================================================================
# ⑥ 結果表示・ダウンロード
# ================================================================
if "result_rows" in st.session_state:
    rows = st.session_state["result_rows"]
    selected_fields = st.session_state.get("selected_fields", OUTPUT_FIELDS)
    family_output_labels_result = st.session_state.get(
        "family_output_labels",
        build_family_output_labels(DEFAULT_FAMILY_COUNTRIES),
    )
    if not isinstance(family_output_labels_result, dict):
        family_output_labels_result = build_family_output_labels(DEFAULT_FAMILY_COUNTRIES)
    selected_fields_display = [
        family_output_labels_result.get(col, col)
        for col in selected_fields
    ]
    input_pub_link_map = st.session_state.get("input_pub_link_map", {})
    if not isinstance(input_pub_link_map, dict):
        input_pub_link_map = {}

    st.header("4. 結果")

    covered_fields = st.session_state.get("input_covered_fields") or []
    if covered_fields:
        st.info(
            "入力列で充足されるため API 取得を抑止した項目: "
            f"{len(covered_fields)} 件"
        )
        with st.expander("API取得抑止項目の一覧"):
            st.write(covered_fields)

    with st.expander("JP-NET 日本語置換 (オプション)"):
        jpnet_bytes, jpnet_count = jp_substitution.build_jpnet_number_text(
            st.session_state["result_rows"]
        )
        dps_bytes, _ = jp_substitution.build_jpnet_number_text(
            st.session_state["result_rows"], convert=False
        )
        dl1, dl2 = st.columns(2)
        dl1.download_button(
            label="⬇️ JP/WO番号をダウンロード（JP-NET形式）",
            data=jpnet_bytes,
            file_name=f"{time.strftime('%Y%m%d')}_JP_WO番号.DNO",
            mime="text/plain",
            disabled=jpnet_count == 0,
            key="jpnet_numbers_dl",
            width="stretch",
        )
        dl2.download_button(
            label="⬇️ JP/WO番号をダウンロード（DPS形式）",
            data=dps_bytes,
            file_name=f"{time.strftime('%Y%m%d')}_JP_WO番号_DPS.txt",
            mime="text/plain",
            disabled=jpnet_count == 0,
            key="dps_numbers_dl",
            width="stretch",
        )
        st.caption(f"JP/WO 番号 {jpnet_count} 件（WOは言語を判定せず全件出力）")
        jp_priority = st.radio(
            "出願人/権利者の優先順位",
            list(jp_substitution.PRIORITY),
            horizontal=True,
            key="jp_priority",
        )
        st.caption(" → ".join(jp_substitution.PRIORITY[jp_priority]))
        jp_csv = st.file_uploader("日本語データ（JP-NET CSV）", type=["csv"], key="jp_csv")
        st.info(
            "必要に応じてJP-NETから、以下の情報を含むCSV形式でダウンロードしてください。（作成モード:タイプ3、番号形式:英数、コード:コード）\n\n"
            "**番号照合に必要な列**：「公報種別」と「公報番号」（必須）。公開・登録・公告など公報ごとに照合します。"
            "WOは「国際公開番号」でも照合します。\n\n"
            "**置換用の列**：発明（考案）名称、出願人、出願人（審）、権利者（審）、発明（考案）者、要約、"
            "独立請求項、請求の範囲、ステータス情報。必要な置換項目の列だけで構いません。"
        )
        if jp_csv is None:
            st.session_state.pop("jp_sub", None)
        elif st.button("置換実行", key="jp_run"):
            try:
                jp_index, jp_csv_fields = jp_substitution.build_index(
                    jp_substitution.read_csv(jp_csv.getvalue()),
                    jp_substitution.PRIORITY[jp_priority],
                )
                st.session_state["jp_sub"] = jp_substitution.substitute_rows(
                    rows, jp_index, jp_csv_fields, selected_fields
                )
            except Exception as e:
                st.session_state.pop("jp_sub", None)
                st.error(f"JP-NET置換に失敗しました: {e}")

        jp_sub = st.session_state.get("jp_sub")
        if jp_sub:
            rows = jp_sub["rows"]
            st.info(
                f"置換列: {', '.join(jp_sub['replaced']) or 'なし'}"
                + (f"　／　対象外（CSVに列なし）: {', '.join(jp_sub['skipped'])}" if jp_sub["skipped"] else "")
            )
            c1, c2, c3 = st.columns(3)
            c1.metric("JP/WO 件数", jp_sub["target"])
            c2.metric("置換", len(jp_sub["changes"]))
            c3.metric("未一致", len(jp_sub["unmatched"]))
            if jp_sub["changes"]:
                with st.expander("置換結果"):
                    st.dataframe(pd.DataFrame(jp_sub["changes"]), hide_index=True, width="stretch")
            if jp_sub["unmatched"]:
                with st.expander("未一致"):
                    st.dataframe(pd.DataFrame(jp_sub["unmatched"]), hide_index=True, width="stretch")

    dated_base_name = f"{time.strftime('%Y%m%d')}_特許データファイル"
    if jp_sub:
        dated_base_name += "_JP"

    df_out = pd.DataFrame(rows)
    pub_series = df_out["公報番号"] if "公報番号" in df_out.columns else pd.Series("", index=df_out.index)
    for col in selected_fields:
        if col in LINK_FIELDS:
            df_out[col] = pub_series.map(lambda v, f=col: patent_links.build_link(f, v))
    for col in selected_fields:
        if col not in df_out.columns:
            df_out[col] = ""
    df_out = df_out[selected_fields]
    df_out = df_out.rename(columns={
        src: dst
        for src, dst in family_output_labels_result.items()
        if src in df_out.columns and src != dst
    })
    df_out = df_out[selected_fields_display]

    # 列幅定義（画面表示・Excel出力で共用）
    _col_widths = dict(COLUMN_WIDTHS)
    for base in ("五庁有効ファミリ", "五庁失効ファミリ", "その他ファミリ"):
        dynamic_name = family_output_labels_result.get(base, base)
        _col_widths[dynamic_name] = 30

    preview_cols = list(selected_fields_display)

    # column_config で全列を統一幅に設定
    col_config_dict = {}
    for col_name in preview_cols:
        if col_name in LINK_FIELDS:
            col_config_dict[col_name] = column_config.LinkColumn(
                col_name,
                width="small",
                display_text=patent_links.LINK_DISPLAY_TEXT[col_name],
            )
        else:
            col_config_dict[col_name] = column_config.Column(width="small")

    st.dataframe(df_out[preview_cols], column_config=col_config_dict, width='stretch', height=420)

    xlsx_bytes, csv_bytes = _get_export_bytes(df_out, input_pub_link_map, _col_widths)

    st.download_button(
        label="⬇️ Excel ダウンロード",
        data=xlsx_bytes,
        file_name=f"{dated_base_name}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    st.download_button(
        label="⬇️ CSV ダウンロード",
        data=csv_bytes,
        file_name=f"{dated_base_name}.csv",
        mime="text/csv",
    )
