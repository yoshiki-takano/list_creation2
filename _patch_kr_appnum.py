# -*- coding: utf-8 -*-
import sys

path = "streamlit_app.py"
with open(path, encoding="utf-8") as f:
    src = f.read()

changes = 0

# 1. Update _DWPI_FIELDS to include APPLICATION_NUMBER
old_fields = (
    '    _DWPI_FIELDS = [\n'
    '        "DWPI_ACCESSION_NUMBER",\n'
    '        "PUBLICATION_NUMBER",\n'
    '        "APPLICATION_DATE",\n'
    '        "ASSIGNEE_NAME",\n'
    '        "INVENTOR_NAME",\n'
    '        "CPC_CURRENT",\n'
    '    ]'
)
new_fields = (
    '    _DWPI_FIELDS = [\n'
    '        "DWPI_ACCESSION_NUMBER",\n'
    '        "APPLICATION_NUMBER",\n'
    '        "PUBLICATION_NUMBER",\n'
    '        "APPLICATION_DATE",\n'
    '        "ASSIGNEE_NAME",\n'
    '        "INVENTOR_NAME",\n'
    '        "CPC_CURRENT",\n'
    '    ]'
)

if old_fields in src:
    src = src.replace(old_fields, new_fields, 1)
    print("OK: _DWPI_FIELDS updated")
    changes += 1
else:
    print("ERROR: _DWPI_FIELDS pattern not found", file=sys.stderr)

# 2. Insert APPLICATION_NUMBER fallback block before _supplement_kr_registered_in_rows
marker = "\n\ndef _supplement_kr_registered_in_rows(rows: list[dict]) -> None:"

app_fallback = '''

    # --- APPLICATION_NUMBER ベースの最終フォールバック検索 ---
    # DWPI_ACCESSION_NUMBER / PUBLICATION_NUMBER 検索後もなお欠損があるものを対象とする
    def _still_missing(doc: dict) -> bool:
        return (
            not str(doc.get("APPLICATION_DATE", "") or "").strip()
            or not _is_nonempty_text(doc.get("_ASSIGNEE_CANDIDATES"))
            or not _is_nonempty_text(doc.get("_INVENTOR_CANDIDATES"))
            or not str(doc.get("CPC_CURRENT", "") or "").strip()
        )

    target_apps_by_pub: dict[str, str] = {}
    for d in merged_docs:
        pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
        if not _is_kr_registered(pub):
            continue
        if not _still_missing(d):
            continue
        app = str(d.get("APPLICATION_NUMBER", "") or "").strip()
        if app:
            target_apps_by_pub[pub] = app

    if target_apps_by_pub:
        apps = list(OrderedDict.fromkeys(target_apps_by_pub.values()))
        app_fallback_docs, _ = _search_docs_with_basic_in_fallback_tolerant(
            "APPLICATION_NUMBER", apps, _DWPI_FIELDS, api_key,
            timeout=(10, 120),
        )

        # app_upper -> list of records
        app_fallback_map: dict[str, list[dict]] = {}
        for doc in app_fallback_docs:
            an = str(doc.get("APPLICATION_NUMBER", "") or "").strip().upper()
            if an:
                app_fallback_map.setdefault(an, []).append(doc)

        for d in merged_docs:
            pub = str(d.get("PUBLICATION_NUMBER", "") or "").strip()
            if pub not in target_apps_by_pub:
                continue
            app_key = target_apps_by_pub[pub].upper()
            records = app_fallback_map.get(app_key, [])
            if not records:
                continue
            _apply_supplement_records(d, pub, records)


def _supplement_kr_registered_in_rows(rows: list[dict]) -> None:'''

if marker in src:
    src = src.replace(marker, app_fallback, 1)
    print("OK: APPLICATION_NUMBER fallback block inserted")
    changes += 1
else:
    print("ERROR: marker for _supplement_kr_registered_in_rows not found", file=sys.stderr)

if changes == 2:
    with open(path, "w", encoding="utf-8") as f:
        f.write(src)
    print("Done. File written.")
else:
    print("Aborted: not all changes applied.", file=sys.stderr)
    sys.exit(1)
