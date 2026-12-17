"""Intake column mapping: the most specific synonym wins (FR-IN-2).

A real procurement sheet's "Unit price" column used to be claimed by ``uom``, because
COLUMN_SYNONYMS lists ``uom`` before ``target_price`` and its first alias, "unit", was matched as a
substring. The prices ("21000", "45") then became the unit of measure, ``normalize_uom`` passed them
through unchanged, neither was a known unit, and every row was rejected UNKNOWN_UOM. These tests pin
the mapping rule and the import stats so a reordering of the synonym table cannot silently break a
field again.
"""
from __future__ import annotations

import io

import pytest

from app.services.catalog_data import COLUMN_SYNONYMS
from app.services.intake import _match_field, find_header_row

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

ALIASES = [(field, synonym) for field, synonyms in COLUMN_SYNONYMS.items() for synonym in synonyms]


def _xlsx(header: list, rows: list) -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "PR"
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _upload(data: bytes) -> dict:
    return {"file": ("request.xlsx", data, XLSX_MEDIA_TYPE)}


@pytest.mark.parametrize(("header", "field"), [
    ("Unit price", "target_price"),
    ("Unit Price (SAR)", "target_price"),
    ("UNIT PRICE", "target_price"),
    ("Unit", "uom"),
    ("UOM", "uom"),
    ("Item code", "sku"),
    ("Required by", "needed_by"),
])
def test_the_most_specific_synonym_wins(header: str, field: str) -> None:
    assert _match_field(header) == field


def test_a_header_row_with_both_unit_columns_maps_each_column() -> None:
    header = ["Item description", "Qty", "Unit", "Unit price"]
    index, mapping = find_header_row([header, ["Rebar 12mm B420D", "50", "t", "21000"]])

    assert index == 0
    assert mapping == {0: "description", 1: "quantity", 2: "uom", 3: "target_price"}


async def test_a_sheet_without_a_unit_column_keeps_the_price_out_of_the_unit(client, buyer) -> None:
    data = _xlsx(
        ["Description", "Quantity", "Unit price"],
        [["Rebar 12mm B420D", 50, 21000], ["Stretch film 500mm", 400, 45]],
    )

    resp = await client.post("/api/v1/intake/excel/preview", headers=buyer["headers"],
                             files=_upload(data))
    assert resp.status_code in {200, 201}, resp.text
    body = resp.json()

    assert body["suggested_mapping"] == {
        "Description": "description",
        "Quantity": "quantity",
        "Unit price": "target_price",
    }
    assert [row["uom"] for row in body["rows"]] == ["", ""]
    assert [row["target_price"] for row in body["rows"]] == ["21000", "45"]
    assert body["stats"]["rows"] == 2
    assert body["stats"]["valid"] == 2
    assert body["stats"]["invalid"] == 0


async def test_a_unit_column_after_the_price_does_not_drop_the_price(client, buyer) -> None:
    data = _xlsx(
        ["Description", "Quantity", "Unit price", "Unit"],
        [["Rebar 12mm B420D", 50, 21000, "t"], ["Stretch film 500mm", 400, 45, "roll"]],
    )

    resp = await client.post("/api/v1/intake/excel/preview", headers=buyer["headers"],
                             files=_upload(data))
    assert resp.status_code in {200, 201}, resp.text
    body = resp.json()

    assert body["suggested_mapping"] == {
        "Description": "description",
        "Quantity": "quantity",
        "Unit price": "target_price",
        "Unit": "uom",
    }
    assert [row["uom"] for row in body["rows"]] == ["t", "roll"]
    assert [row["target_price"] for row in body["rows"]] == ["21000", "45"]
    assert body["stats"]["rows"] == 2
    assert body["stats"]["valid"] == 2
    assert body["stats"]["invalid"] == 0


async def test_a_sheet_with_a_unit_price_column_imports_every_row(client, buyer) -> None:
    data = _xlsx(
        ["Description", "Quantity", "Unit", "Unit price"],
        [["Rebar 12mm B420D", 50, "t", 21000], ["Stretch film 500mm", 400, "roll", 45]],
    )

    resp = await client.post("/api/v1/intake/excel/preview", headers=buyer["headers"],
                             files=_upload(data))
    assert resp.status_code in {200, 201}, resp.text
    body = resp.json()

    assert body["suggested_mapping"] == {
        "Description": "description",
        "Quantity": "quantity",
        "Unit": "uom",
        "Unit price": "target_price",
    }
    assert [row["uom"] for row in body["rows"]] == ["t", "roll"]
    assert [row["target_price"] for row in body["rows"]] == ["21000", "45"]
    assert body["stats"] == {"rows": 2, "valid": 2, "invalid": 0, "manual_correction_ratio": 0.0}
    assert body["errors"] == []


@pytest.mark.parametrize(("field", "synonym"), ALIASES)
def test_every_alias_still_maps_to_its_own_field(field: str, synonym: str) -> None:
    assert _match_field(synonym) == field


def test_the_alias_table_is_fully_covered() -> None:
    assert ALIASES, "the synonym table must not be empty"
    assert set(COLUMN_SYNONYMS) == {field for field, _ in ALIASES}
