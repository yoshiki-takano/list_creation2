# -*- coding: utf-8 -*-
"""Cover / List シートを持つ Excel ブックの生成。"""

import io
import os
import time
import xml.etree.ElementTree as ET
import zipfile

import pandas as pd
import xlsxwriter

from patent_links import LINK_DISPLAY_TEXT

ASSET_DIR = os.path.dirname(os.path.abspath(__file__))
LOGO_FILE_NAME = "Clarivate-Logo-RGB_Horizontal-composition_Color7.png"
PDF_ICON_FILE_NAME = "pdf_icon.png"

EXCEL_CELL_LIMIT = 32767
TRUNCATION_NOTE = "＜文字数が切り詰められました＞"

XDR_NS = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _patch_drawing_xml(raw: bytes) -> bytes:
    """drawing XML 内の twoCellAnchor → oneCellAnchor 変換を行う。"""
    ns = {"xdr": XDR_NS, "a": A_NS}
    ET.register_namespace("xdr", XDR_NS)
    ET.register_namespace("a", A_NS)
    ET.register_namespace("r", R_NS)

    root = ET.fromstring(raw)
    changed = False

    for tca in root.findall("xdr:twoCellAnchor", ns):
        # <a:ext cx="..." cy="..."> から絶対サイズを取得
        a_ext = tca.find(".//a:ext", ns)
        if a_ext is None:
            continue
        cx = a_ext.attrib.get("cx")
        cy = a_ext.attrib.get("cy")
        if not cx or not cy:
            continue

        # <xdr:from> を保持
        xdr_from = tca.find("xdr:from", ns)
        if xdr_from is None:
            continue

        # <xdr:to> を削除
        xdr_to = tca.find("xdr:to", ns)
        if xdr_to is not None:
            tca.remove(xdr_to)

        # <xdr:ext cx="..." cy="..."/> を <xdr:from> の直後に挿入
        xdr_ext = ET.SubElement(tca, f"{{{XDR_NS}}}ext")
        xdr_ext.set("cx", cx)
        xdr_ext.set("cy", cy)
        # xdr:ext は from の直後に来る必要がある
        children = list(tca)
        tca.remove(xdr_ext)
        from_idx = children.index(xdr_from)
        tca.insert(from_idx + 1, xdr_ext)

        # タグ名を変更: twoCellAnchor → oneCellAnchor
        tca.tag = f"{{{XDR_NS}}}oneCellAnchor"
        # editAs 属性を削除（oneCellAnchor には不要）
        if "editAs" in tca.attrib:
            del tca.attrib["editAs"]

        changed = True

    if not changed:
        return raw

    return ET.tostring(root, xml_declaration=True, encoding="UTF-8")


def _convert_twocell_to_onecell(xlsx_buf: io.BytesIO) -> io.BytesIO:
    """xlsxwriter が生成する twoCellAnchor を oneCellAnchor に変換する。

    twoCellAnchor は画像サイズを 2 つのセル座標間の距離で定義するため、
    Excel がセルを描画する際のピクセル幅が xlsxwriter の想定と異なると
    画像の縦横比が崩れる。oneCellAnchor は <xdr:ext cx cy/> で絶対サイズ
    を指定するため、セルサイズに依存しない。
    """
    src = zipfile.ZipFile(xlsx_buf, "r")
    drawing_names = [
        n for n in src.namelist()
        if n.startswith("xl/drawings/drawing") and n.endswith(".xml")
    ]
    if not drawing_names:
        return xlsx_buf          # 描画なし – そのまま返す

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename in drawing_names:
                data = _patch_drawing_xml(data)
            dst.writestr(item, data)
    src.close()
    out_buf.seek(0)
    return out_buf


def build_xlsx_bytes(
    df_out: pd.DataFrame,
    input_pub_link_map: dict,
    col_widths: dict,
) -> bytes:
    """Cover シートと List シートを持つ Excel ブックを組み立てて bytes を返す。"""
    xlsx_buf = io.BytesIO()
    workbook = xlsxwriter.Workbook(xlsx_buf, {'in_memory': True})

    # Cover sheet
    cover_ws = workbook.add_worksheet("Cover")
    fmt_cover_base = workbook.add_format({
        'font_name': 'Meiryo UI',
        'font_size': 10,
        'font_color': '#000000',
        'bg_color': '#FFFFFF',
        'pattern': 1,
    })
    fmt_cover_title = workbook.add_format({
        'font_name': 'Meiryo UI',
        'font_size': 24,
        'bold': True,
        'underline': 1,
        'font_color': '#000000',
        'bg_color': '#FFFFFF',
        'pattern': 1,
    })
    fmt_list_title = workbook.add_format({
        'font_name': 'Meiryo UI',
        'font_size': 14,
        'bold': True,
        'font_color': '#000000',
        'bg_color': '#FFFFFF',
        'pattern': 1,
    })

    # Apply white background and base font to entire sheet via full column range.
    cover_ws.set_column(0, 16383, 8.43, fmt_cover_base)
    cover_ws.write('B3', '株式会社○○ 御中', fmt_cover_title)
    cover_ws.write('B14', '特許データファイル', fmt_list_title)
    cover_ws.write('B17', time.strftime('%Y/%m/%d'), fmt_cover_base)
    cover_ws.write('B18', 'クラリベイト・アナリティクス・ジャパン株式会社', fmt_cover_base)
    logo_path = os.path.join(ASSET_DIR, LOGO_FILE_NAME)
    if os.path.isfile(logo_path):
        cover_ws.insert_image('B20', logo_path, {
            # セルサイズの影響を受けず、画像ファイルを無加工の等倍で配置する。
            'object_position': 3,
            'x_scale': 1.0,
            'y_scale': 1.0,
        })

    worksheet = workbook.add_worksheet("List")

    fmt_header = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10, 'bold': True,
        'border': 1, 'valign': 'vcenter',
        'bg_color': '#DFE1E2',
    })
    fmt_body = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10,
        'border': 1, 'valign': 'top', 'text_wrap': True,
    })
    fmt_pub_link = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10,
        'border': 1, 'valign': 'top', 'text_wrap': True,
        'font_color': '#0563C1', 'underline': True,
    })
    fmt_pdf_fallback = workbook.add_format({
        'font_name': 'Meiryo UI', 'font_size': 10,
        'border': 1, 'valign': 'vcenter', 'align': 'center',
        'font_color': '#0563C1', 'underline': True,
    })

    cols = list(df_out.columns)
    pdf_col_idx = cols.index("PDFリンク") if "PDFリンク" in cols else None
    pub_col_idx = cols.index("公報番号") if "公報番号" in cols else None
    link_col_labels = {
        ci: LINK_DISPLAY_TEXT[cname] for ci, cname in enumerate(cols) if cname in LINK_DISPLAY_TEXT
    }
    for ci, cname in enumerate(cols):
        worksheet.set_column(ci, ci, col_widths.get(str(cname), 10))

    # 先頭行を固定（Freeze panes）
    worksheet.freeze_panes(1, 0)

    # ヘッダー行
    worksheet.set_row(0, 18)
    for ci, cname in enumerate(cols):
        worksheet.write(0, ci, cname, fmt_header)

    # PDF アイコンファイル確認
    pdf_icon_path = os.path.join(ASSET_DIR, PDF_ICON_FILE_NAME)
    can_embed_pdf_icon = os.path.isfile(pdf_icon_path)

    # データ行
    for ri, row_dict in enumerate(df_out.to_dict('records'), start=1):
        worksheet.set_row(ri, 80)
        for ci, cname in enumerate(cols):
            raw = row_dict.get(cname)
            try:
                is_na = pd.isna(raw)
            except (TypeError, ValueError):
                is_na = False
            val = "" if is_na else str(raw)
            if len(val) > EXCEL_CELL_LIMIT:
                val = val[:EXCEL_CELL_LIMIT - len(TRUNCATION_NOTE)] + TRUNCATION_NOTE

            if pub_col_idx is not None and ci == pub_col_idx:
                pub_key = val.strip().upper()
                pub_url = str(input_pub_link_map.get(pub_key, "")).strip()
                if pub_url.lower().startswith(("http://", "https://")):
                    worksheet.write_url(ri, ci, pub_url, fmt_pub_link, val)
                else:
                    worksheet.write_string(ri, ci, val, fmt_body)
                continue

            if ci in link_col_labels:
                url = val.strip()
                if url.startswith("https://") and '"' not in url:
                    label = link_col_labels[ci]
                    # HYPERLINK formulas avoid Excel's 65,530 hyperlinks-per-sheet limit.
                    worksheet.write_formula(ri, ci, f'=HYPERLINK("{url}","{label}")', fmt_pub_link, label)
                else:
                    worksheet.write_string(ri, ci, "", fmt_body)
                continue

            if pdf_col_idx is not None and ci == pdf_col_idx:
                url = val.strip()
                if url.lower().startswith(("http://", "https://")):
                    # 空セルを書いて罫線を保持
                    worksheet.write(ri, ci, "", fmt_body)
                    if can_embed_pdf_icon:
                        # 画像自体にハイパーリンクを埋め込む
                        worksheet.insert_image(ri, ci, pdf_icon_path, {
                            'url': url,
                            'object_position': 1,
                            'x_scale': 1,
                            'y_scale': 1,
                            'x_offset': 4,
                            'y_offset': 4,
                        })
                    else:
                        # アイコン未配置時は「📄」テキストリンク
                        worksheet.write_url(ri, ci, url, fmt_pdf_fallback, "📄")
                else:
                    worksheet.write_string(ri, ci, val, fmt_body)
            else:
                # write() だと "=..." が数式として保存されるため文字列に固定する
                worksheet.write_string(ri, ci, val, fmt_body)

    workbook.close()
    xlsx_buf.seek(0)
    xlsx_buf = _convert_twocell_to_onecell(xlsx_buf)
    return xlsx_buf.getvalue()
