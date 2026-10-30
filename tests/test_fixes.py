# -*- coding: utf-8 -*-
import io
import tempfile
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests
from openpyxl import Workbook, load_workbook

import api_client
import extract_pub_links_from_excel as links
import fetch_dwpi_publication_number_from_dwpi_accession as dwpi_cli
import patent_core
from excel_export import EXCEL_CELL_LIMIT, TRUNCATION_NOTE, build_xlsx_bytes
from pipeline import build_phase1_doc_fields


def _list_sheet(df: pd.DataFrame):
    wb = load_workbook(io.BytesIO(build_xlsx_bytes(df, {}, {})))
    return wb["List"]


def test_excel_long_text_gets_truncation_note():
    ws = _list_sheet(pd.DataFrame({"全請求項": ["A" * (EXCEL_CELL_LIMIT + 100)]}))
    value = ws["A2"].value
    assert len(value) == EXCEL_CELL_LIMIT
    assert value.endswith(TRUNCATION_NOTE)


def test_excel_text_at_limit_is_unchanged():
    text = "A" * EXCEL_CELL_LIMIT
    assert _list_sheet(pd.DataFrame({"全請求項": [text]}))["A2"].value == text


def test_excel_formula_like_text_stays_string():
    cell = _list_sheet(pd.DataFrame({"MEMO1": ["=1+1"]}))["A2"]
    assert cell.data_type == "s"
    assert cell.value == "=1+1"


def test_excel_link_columns_are_hyperlink_formulas():
    url = "https://worldwide.espacenet.com/patent/search?q=pn%3DJP2020123456A"
    ws = _list_sheet(pd.DataFrame({"Espacenetリンク": [url, ""], "J-PlatPatリンク": ["", 'https://x"y']}))
    assert ws["A2"].value == f'=HYPERLINK("{url}","Espacenet で開く")'
    assert ws["A3"].value in (None, "")
    assert ws["B2"].value in (None, "")
    assert ws["B3"].value in (None, "")


def test_norm_number_keeps_range():
    assert patent_core._norm_number("0017-0018") == "17-18"
    assert patent_core._norm_number("CLM-00015") == "15"


def test_all_claims_expands_number_range():
    out = patent_core.pick_all_claims_en(
        {"orig": {"en": ['<claim num="17-18">Canceled</claim>']}}
    )
    assert out == ["17. Canceled", "18. Canceled"]


def test_all_claims_falls_back_to_mat_en_when_orig_has_no_english():
    out = patent_core.pick_all_claims_en(
        {"orig": {"ja": ["日本語"]}, "mat": {"en": ["1. A device."]}}
    )
    assert out == ["1. A device."]


def test_phase1_doc_fields_request_application_number_for_dates():
    for field in ("出願日", "公開日", "DSI index"):
        assert "APPLICATION_NUMBER" in build_phase1_doc_fields({field})


def test_links_use_first_sheet_not_active_sheet():
    with tempfile.TemporaryDirectory() as directory:
        wb = Workbook()
        wb.active.title = "First"
        wb.active.append(["公報番号", "PDFリンク"])
        wb.active.append(["US1A1", "https://example.test/first.pdf"])
        other = wb.create_sheet("Other")
        other.append(["公報番号", "PDFリンク"])
        other.append(["US1A1", "https://example.test/other.pdf"])
        wb.active = 1
        path = Path(directory) / "input.xlsx"
        wb.save(path)
        rows = links.extract_pub_links(str(path), None, 1)
    assert rows[0]["PDFリンク"] == "https://example.test/first.pdf"


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"HTTP {status}", response=response)


def test_publication_docs_tolerant_isolates_504_value():
    def fake_fetch(field, chunk, fields, api_key):
        if "BAD" in chunk:
            raise _http_error(504)
        return [{"PUBLICATION_NUMBER": v} for v in chunk]

    with patch.object(patent_core, "fetch_by_in", side_effect=fake_fetch):
        docs, bad = api_client.fetch_publication_docs_tolerant(
            ["US1A1", "BAD", "US2A1"], ["GUID"], "key"
        )
    assert bad == ["BAD"]
    assert {d["PUBLICATION_NUMBER"] for d in docs} == {"US1A1", "US2A1"}


def test_publication_docs_tolerant_still_raises_on_auth_error():
    with patch.object(patent_core, "fetch_by_in", side_effect=_http_error(401)):
        try:
            api_client.fetch_publication_docs_tolerant(["US1A1"], ["GUID"], "key")
        except requests.HTTPError:
            return
    raise AssertionError("401 は握りつぶさず送出されること")


def test_dwpi_cli_fetches_all_pages():
    pages = [
        {"result": [{"DWPI_ACCESSION_NUMBER": "A", "DWPI_PUBLICATION_NUMBER": f"US{i}A1"} for i in range(1000)]},
        {"result": [{"DWPI_ACCESSION_NUMBER": "A", "DWPI_PUBLICATION_NUMBER": "EP1A1"}]},
    ]
    with patch.object(dwpi_cli, "_post_with_retry", side_effect=pages) as post:
        out = dwpi_cli.fetch_dwpi_publication_numbers(["A"], "key")
    assert len(out[0]["dwpi_publication_numbers"]) == 1001
    assert [c.args[2]["OFFSET"] for c in post.call_args_list] == [0, 1000]
