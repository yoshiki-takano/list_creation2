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
HYPERLINK_FORMULA_RE = re.compile(r'^\s*(?:=)?\s*HYPERLINK\(\s*"([^"]+)"', re.IGNORECASE)

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def _normalize_header(value) -> str:
    if value is None:
        return ""
    return str(value).strip().upper().replace("_", " ")


def _find_pub_column(ws, header_row: int) -> Optional[int]:
    normalized_candidates = {_normalize_header(x) for x in HEADER_CANDIDATES}
    for col in range(1, ws.max_column + 1):
        cell_val = ws.cell(row=header_row, column=col).value
        if _normalize_header(cell_val) in normalized_candidates:
            return col
    return None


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


def _xlsx_fallback_extract(input_path: str, sheet_name: Optional[str], header_row: int) -> list[dict]:
    with zipfile.ZipFile(input_path, "r") as zf:
        sheet_path = _read_sheet_path(zf, sheet_name)
        shared_strings = _load_shared_strings(zf)
        hyperlinks = _load_sheet_hyperlinks(zf, sheet_path)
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
        for (r_idx, c_idx), (val, _) in cell_map.items():
            if r_idx == header_row and _normalize_header(val) in candidates:
                pub_col = c_idx
                break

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

            rows.append({
                "row": r,
                "公報番号": val,
                "公報番号リンク": link,
            })

        return rows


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
        ws = wb[sheet_name] if sheet_name else wb.active
        pub_col = _find_pub_column(ws, header_row)
        if pub_col is None:
            candidates_text = ", ".join(HEADER_CANDIDATES)
            raise ValueError(f"公報番号列が見つかりませんでした。候補: {candidates_text}")

        rows: list[dict] = []
        for r in range(header_row + 1, ws.max_row + 1):
            cell = ws.cell(row=r, column=pub_col)
            pub_val = "" if cell.value is None else str(cell.value).strip()
            link = _extract_link_from_cell(cell)
            rows.append(
                {
                    "row": r,
                    "公報番号": pub_val,
                    "公報番号リンク": link,
                }
            )
        return rows
    finally:
        wb.close()


def write_csv(path: str, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["row", "公報番号", "公報番号リンク"])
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
    parser.add_argument("--sheet", default=None, help="対象シート名（省略時はアクティブシート）")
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
    print(f"done: rows={len(rows)} links={link_count} out={args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
