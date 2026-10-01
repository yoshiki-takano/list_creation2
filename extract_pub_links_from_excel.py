import argparse
import csv
import json
import os
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from typing import Optional

from openpyxl import load_workbook


HEADER_CANDIDATES = ["公報番号", "PUBLICATION NUMBER", "PUBLICATION_NUMBER"]
PDF_HEADER_CANDIDATES = ["PDFリンク", "PDF コピー", "PDF copy"]
HYPERLINK_FORMULA_RE = re.compile(r'^\s*(?:=)?\s*HYPERLINK\(\s*"([^"]+)"', re.IGNORECASE)

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
NS_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
REL_TYPE_DRAWING = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing"


def _normalize_header(value) -> str:
    if value is None:
        return ""
    return str(value).strip().upper().replace("_", " ")


def _find_header_column(ws, header_row: int, candidates: list[str]) -> Optional[int]:
    normalized_candidates = {_normalize_header(x) for x in candidates}
    for col in range(1, ws.max_column + 1):
        cell_val = ws.cell(row=header_row, column=col).value
        if _normalize_header(cell_val) in normalized_candidates:
            return col
    return None


def _find_pub_column(ws, header_row: int) -> Optional[int]:
    return _find_header_column(ws, header_row, HEADER_CANDIDATES)


def _col_letters_to_index(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        if "A" <= ch <= "Z":
            n = n * 26 + (ord(ch) - ord("A") + 1)
    return n


def _split_cell_ref(cell_ref: str) -> tuple[int, int]:
    m = re.match(r"^([A-Z]+)(\d+)$", str(cell_ref).upper())
    if not m:
        return 0, 0
    return _col_letters_to_index(m.group(1)), int(m.group(2))


def _iter_range_refs(ref_text: str):
    txt = str(ref_text or "").strip().upper()
    if not txt:
        return
    if ":" not in txt:
        c, r = _split_cell_ref(txt)
        if c > 0 and r > 0:
            yield c, r
        return

    left, right = txt.split(":", 1)
    c1, r1 = _split_cell_ref(left)
    c2, r2 = _split_cell_ref(right)
    if min(c1, r1, c2, r2) <= 0:
        return
    c_lo, c_hi = min(c1, c2), max(c1, c2)
    r_lo, r_hi = min(r1, r2), max(r1, r2)
    for rr in range(r_lo, r_hi + 1):
        for cc in range(c_lo, c_hi + 1):
            yield cc, rr


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    path = "xl/sharedStrings.xml"
    if path not in zf.namelist():
        return []
    root = ET.fromstring(zf.read(path))
    out: list[str] = []
    for si in root.findall(f".//{{{NS_MAIN}}}si"):
        texts = [t.text or "" for t in si.findall(f".//{{{NS_MAIN}}}t")]
        out.append("".join(texts))
    return out


def _read_sheet_path(zf: zipfile.ZipFile, sheet_name: Optional[str]) -> str:
    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    sheets = wb_root.findall(f".//{{{NS_MAIN}}}sheet")
    if not sheets:
        raise ValueError("workbook.xml にシート情報がありません。")

    selected = None
    if sheet_name:
        for sh in sheets:
            if (sh.get("name") or "") == sheet_name:
                selected = sh
                break
        if selected is None:
            raise ValueError(f"指定シートが見つかりません: {sheet_name}")
    else:
        selected = sheets[0]

    rel_id = selected.get(f"{{{NS_DOC_REL}}}id")
    if not rel_id:
        raise ValueError("シートの relationship id を取得できません。")

    rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    for rel in rel_root.findall(f".//{{{NS_PKG_REL}}}Relationship"):
        if rel.get("Id") == rel_id:
            target = rel.get("Target") or ""
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = posixpath.normpath(posixpath.join("xl", target))
            return target

    raise ValueError("シートXMLへの参照を解決できません。")


def _load_sheet_hyperlinks(zf: zipfile.ZipFile, sheet_path: str) -> dict[tuple[int, int], str]:
    rel_path = posixpath.join(
        posixpath.dirname(sheet_path),
        "_rels",
        posixpath.basename(sheet_path) + ".rels",
    )
    rel_map: dict[str, str] = {}
    if rel_path in zf.namelist():
        rel_root = ET.fromstring(zf.read(rel_path))
        for rel in rel_root.findall(f".//{{{NS_PKG_REL}}}Relationship"):
            rid = rel.get("Id") or ""
            target = (rel.get("Target") or "").strip()
            if rid and target:
                rel_map[rid] = target

    sheet_root = ET.fromstring(zf.read(sheet_path))
    out: dict[tuple[int, int], str] = {}
    for hp in sheet_root.findall(f".//{{{NS_MAIN}}}hyperlink"):
        ref = hp.get("ref") or ""
        rid = hp.get(f"{{{NS_DOC_REL}}}id")
        location = (hp.get("location") or "").strip()
        target = ""
        if rid and rid in rel_map:
            target = rel_map[rid]
        elif location:
            target = "#" + location

        if target:
            for cc, rr in _iter_range_refs(ref):
                out[(rr, cc)] = target
    return out


def _resolve_part_path(base_dir: str, target: str) -> str:
    t = (target or "").strip()
    if not t:
        return ""
    if t.startswith("/"):
        return t.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, t))


def _read_part_rels(zf: zipfile.ZipFile, part_path: str) -> dict[str, str]:
    rel_path = posixpath.join(
        posixpath.dirname(part_path),
        "_rels",
        posixpath.basename(part_path) + ".rels",
    )
    if rel_path not in zf.namelist():
        return {}
    rel_root = ET.fromstring(zf.read(rel_path))
    out: dict[str, str] = {}
    for rel in rel_root.findall(f".//{{{NS_PKG_REL}}}Relationship"):
        rid = rel.get("Id") or ""
        target = (rel.get("Target") or "").strip()
        if rid and target:
            out[rid] = target
    return out


def _load_drawing_hyperlinks(zf: zipfile.ZipFile, sheet_path: str) -> dict[tuple[int, int], str]:
    """図形（画像）に埋め込まれたハイパーリンクを (行, 列) の1始まり座標で返す。

    PDFアイコンのようにセル値ではなく描画オブジェクト側にリンクが持たれる
    ケースを拾うため、drawing パートを直接解析する。
    """
    sheet_dir = posixpath.dirname(sheet_path)
    sheet_rels_raw_path = posixpath.join(
        sheet_dir, "_rels", posixpath.basename(sheet_path) + ".rels"
    )
    if sheet_rels_raw_path not in zf.namelist():
        return {}

    rel_root = ET.fromstring(zf.read(sheet_rels_raw_path))
    drawing_parts = [
        _resolve_part_path(sheet_dir, rel.get("Target") or "")
        for rel in rel_root.findall(f".//{{{NS_PKG_REL}}}Relationship")
        if (rel.get("Type") or "") == REL_TYPE_DRAWING
    ]

    out: dict[tuple[int, int], str] = {}
    for drawing_path in drawing_parts:
        if not drawing_path or drawing_path not in zf.namelist():
            continue
        drawing_rels = _read_part_rels(zf, drawing_path)
        try:
            drawing_root = ET.fromstring(zf.read(drawing_path))
        except ET.ParseError:
            continue

        for anchor in drawing_root:
            frm = anchor.find(f"{{{NS_XDR}}}from")
            if frm is None:
                continue
            col_el = frm.find(f"{{{NS_XDR}}}col")
            row_el = frm.find(f"{{{NS_XDR}}}row")
            if col_el is None or row_el is None:
                continue
            hlink = anchor.find(f".//{{{NS_DRAWING}}}hlinkClick")
            if hlink is None:
                continue
            rid = hlink.get(f"{{{NS_DOC_REL}}}id")
            url = drawing_rels.get(rid, "").strip() if rid else ""
            if not url:
                continue
            try:
                key = (int(row_el.text) + 1, int(col_el.text) + 1)
            except (TypeError, ValueError):
                continue
            out.setdefault(key, url)

    return out


def _load_drawing_hyperlinks_for_sheet(
    input_path: str, sheet_name: Optional[str]
) -> dict[tuple[int, int], str]:
    try:
        with zipfile.ZipFile(input_path, "r") as zf:
            return _load_drawing_hyperlinks(zf, _read_sheet_path(zf, sheet_name))
    except (zipfile.BadZipFile, KeyError, ValueError, ET.ParseError):
        return {}


def _xlsx_fallback_extract(input_path: str, sheet_name: Optional[str], header_row: int) -> list[dict]:
    with zipfile.ZipFile(input_path, "r") as zf:
        sheet_path = _read_sheet_path(zf, sheet_name)
        shared_strings = _load_shared_strings(zf)
        hyperlinks = _load_sheet_hyperlinks(zf, sheet_path)
        drawing_links = _load_drawing_hyperlinks(zf, sheet_path)
        sheet_root = ET.fromstring(zf.read(sheet_path))

        cell_map: dict[tuple[int, int], tuple[str, str]] = {}
        max_row = header_row

        for row_el in sheet_root.findall(f".//{{{NS_MAIN}}}row"):
            row_idx = int(row_el.get("r") or "0")
            if row_idx > max_row:
                max_row = row_idx
            for c_el in row_el.findall(f"{{{NS_MAIN}}}c"):
                ref = c_el.get("r") or ""
                col_idx, parsed_row = _split_cell_ref(ref)
                if col_idx <= 0 or parsed_row <= 0:
                    continue

                t_attr = (c_el.get("t") or "").strip()
                v_el = c_el.find(f"{{{NS_MAIN}}}v")
                f_el = c_el.find(f"{{{NS_MAIN}}}f")
                formula = (f_el.text or "").strip() if f_el is not None and f_el.text else ""

                value = ""
                if t_attr == "s":
                    idx_text = (v_el.text or "").strip() if v_el is not None and v_el.text else ""
                    if idx_text.isdigit():
                        idx = int(idx_text)
                        if 0 <= idx < len(shared_strings):
                            value = shared_strings[idx]
                elif t_attr == "inlineStr":
                    txt_nodes = c_el.findall(f".//{{{NS_MAIN}}}t")
                    value = "".join([(x.text or "") for x in txt_nodes])
                elif v_el is not None and v_el.text is not None:
                    value = str(v_el.text)

                cell_map[(parsed_row, col_idx)] = (value.strip(), formula)

        pub_col = None
        candidates = {_normalize_header(x) for x in HEADER_CANDIDATES}
        pdf_candidates = {_normalize_header(x) for x in PDF_HEADER_CANDIDATES}
        pdf_col = None
        for (r_idx, c_idx), (val, _) in cell_map.items():
            if r_idx != header_row:
                continue
            norm = _normalize_header(val)
            if pub_col is None and norm in candidates:
                pub_col = c_idx
            if pdf_col is None and norm in pdf_candidates:
                pdf_col = c_idx

        if pub_col is None:
            candidates_text = ", ".join(HEADER_CANDIDATES)
            raise ValueError(f"公報番号列が見つかりませんでした。候補: {candidates_text}")

        rows: list[dict] = []
        for r in range(header_row + 1, max_row + 1):
            val, formula = cell_map.get((r, pub_col), ("", ""))
            link = hyperlinks.get((r, pub_col), "")
            if not link and formula:
                m = HYPERLINK_FORMULA_RE.match(formula)
                if m:
                    link = m.group(1).strip()
            elif not link and isinstance(val, str):
                m = HYPERLINK_FORMULA_RE.match(val)
                if m:
                    link = m.group(1).strip()

            pdf_link = ""
            if pdf_col is not None:
                pdf_val, pdf_formula = cell_map.get((r, pdf_col), ("", ""))
                pdf_link = _pick_link(
                    hyperlinks.get((r, pdf_col), ""),
                    drawing_links.get((r, pdf_col), ""),
                    pdf_val,
                    pdf_formula,
                )

            rows.append({
                "row": r,
                "公報番号": val,
                "公報番号リンク": link,
                "PDFリンク": pdf_link,
            })

        return rows


def _pick_link(cell_link: str, drawing_link: str, value: str, formula: str = "") -> str:
    """セル / 図形 / 数式 / 直値 の順でリンク候補を採用する。"""
    for cand in (cell_link, drawing_link):
        if str(cand or "").strip():
            return str(cand).strip()
    for text in (formula, value):
        if isinstance(text, str) and text.strip():
            m = HYPERLINK_FORMULA_RE.match(text)
            if m:
                return m.group(1).strip()
            if text.strip().lower().startswith(("http://", "https://")):
                return text.strip()
    return ""


def _extract_link_from_cell(cell) -> str:
    if cell.hyperlink and getattr(cell.hyperlink, "target", None):
        return str(cell.hyperlink.target).strip()

    if isinstance(cell.value, str):
        m = HYPERLINK_FORMULA_RE.match(cell.value)
        if m:
            return m.group(1).strip()

    return ""


def extract_pub_links(input_path: str, sheet_name: Optional[str], header_row: int) -> list[dict]:
    try:
        wb = load_workbook(input_path, data_only=False, read_only=False)
    except KeyError as e:
        msg = str(e)
        if "xl/drawings/NULL" in msg:
            return _xlsx_fallback_extract(input_path, sheet_name, header_row)
        raise

    try:
        # 入力データ読み込み(pandas の既定=先頭シート)と対象を揃える
        ws = wb[sheet_name] if sheet_name else wb.worksheets[0]
        pub_col = _find_pub_column(ws, header_row)
        if pub_col is None:
            candidates_text = ", ".join(HEADER_CANDIDATES)
            raise ValueError(f"公報番号列が見つかりませんでした。候補: {candidates_text}")

        pdf_col = _find_header_column(ws, header_row, PDF_HEADER_CANDIDATES)
        drawing_links = (
            _load_drawing_hyperlinks_for_sheet(input_path, ws.title)
            if pdf_col is not None
            else {}
        )

        rows: list[dict] = []
        for r in range(header_row + 1, ws.max_row + 1):
            cell = ws.cell(row=r, column=pub_col)
            pub_val = "" if cell.value is None else str(cell.value).strip()
            link = _extract_link_from_cell(cell)

            pdf_link = ""
            if pdf_col is not None:
                pdf_cell = ws.cell(row=r, column=pdf_col)
                pdf_link = _pick_link(
                    _extract_link_from_cell(pdf_cell),
                    drawing_links.get((r, pdf_col), ""),
                    "" if pdf_cell.value is None else str(pdf_cell.value),
                )

            rows.append(
                {
                    "row": r,
                    "公報番号": pub_val,
                    "公報番号リンク": link,
                    "PDFリンク": pdf_link,
                }
            )
        return rows
    finally:
        wb.close()


def write_csv(path: str, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["row", "公報番号", "公報番号リンク", "PDFリンク"])
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: str, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Excelの公報番号列に埋め込まれたリンクを抽出します。"
    )
    parser.add_argument("--in", dest="input_path", required=True, help="入力Excelファイルパス")
    parser.add_argument("--sheet", default=None, help="対象シート名（省略時は先頭シート）")
    parser.add_argument("--header-row", type=int, default=1, help="ヘッダー行番号（1始まり）")
    parser.add_argument("--out", default="pub_links.csv", help="出力ファイルパス")
    parser.add_argument(
        "--format",
        choices=["csv", "json"],
        default="csv",
        help="出力形式",
    )

    args = parser.parse_args()

    if not os.path.isfile(args.input_path):
        raise FileNotFoundError(f"入力ファイルが見つかりません: {args.input_path}")

    rows = extract_pub_links(args.input_path, args.sheet, args.header_row)

    if args.format == "json":
        write_json(args.out, rows)
    else:
        write_csv(args.out, rows)

    link_count = sum(1 for x in rows if x.get("公報番号リンク"))
    pdf_count = sum(1 for x in rows if x.get("PDFリンク"))
    print(f"done: rows={len(rows)} links={link_count} pdf_links={pdf_count} out={args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
