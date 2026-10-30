# -*- coding: utf-8 -*-
import pytest

from patent_links import ESPACENET_BASE, JPLATPAT_BASE, build_link


@pytest.mark.parametrize(
    "pub, expected",
    [
        ("JP02500001Y2", "JP2500001Y2"),
        ("JP1012440B2", "JPS6412440B2"),
        ("JP1012441B2", "JPH0112441B2"),
        ("JP46012531B2", "JPS4612531B2"),
        ("CN1988102056A", "CN88102056A"),
        ("KR107409B1", "KR0107409B1"),
        ("KR990264B1", "KR100990264B1"),
        ("KR13B1", "KR1000013B1"),
        ("KR485463Y1", "KR200485463Y1"),
        ("KR2083000003695U", "KR830003695U"),
        ("US20160222235A1", "US2016222235A1"),
    ],
)
def test_espacenet_url(pub, expected):
    assert build_link("Espacenetリンク", pub) == ESPACENET_BASE + expected


@pytest.mark.parametrize(
    "pub, expected",
    [
        ("JP2020123456A", "JP-2020-123456/11/ja"),
        ("JP02500001Y2", "JP-2500001/25/ja"),
        ("JP0000001C", "JP-1/15/ja"),
        ("JP46012531B2", "JP-S46-012531/12/ja"),
        ("JP7013126B1", "JP-H07-013126/12/ja"),
        ("US999999A", "US-A-000999999/50/ja"),
        ("EP6042A1", "EP-A-000006042/50/ja"),
        ("CN1985100001B", "CN-B-085100001/50/ja"),
        ("KR199513437B1", "KR-B-950013437/50/ja"),
        ("KR201405583U", "KR-U-140005583/50/ja"),
    ],
)
def test_jplatpat_url(pub, expected):
    assert build_link("J-PlatPatリンク", pub) == f"{JPLATPAT_BASE}/{expected}"


@pytest.mark.parametrize("pub", ["TW202012345A", "", None, float("nan"), "abc"])
def test_jplatpat_unsupported_is_empty(pub):
    assert build_link("J-PlatPatリンク", pub) == ""


def test_espacenet_unparsable_is_empty():
    assert build_link("Espacenetリンク", "not a number") == ""
