"""A space between two scripts must survive the reordering, or Arabic words glue to their numbers."""
from __future__ import annotations

from app.services.pdf_fonts import display_runs, paragraph_is_rtl


def _visual(text: str) -> str:
    return "".join(run for run, _ in display_runs(text))


def test_a_number_inside_an_arabic_phrase_keeps_the_space_after_it():
    # The visual string is what the renderer draws left to right; an RTL paragraph reads from the
    # right, so the word order is mirrored and the spaces must survive the mirroring.
    text = "أسمنت بورتلاندي 50 كجم"
    visual = _visual(text)
    assert visual == "كجم 50 أسمنت بورتلاندي", visual
    assert "50كجم" not in visual, visual


def test_a_label_and_its_value_keep_the_space_between_them():
    text = "تاريخ الإصدار: 2026-03-04"
    visual = _visual(text)
    assert visual == "2026-03-04 تاريخ الإصدار:", visual
    assert "الإصدار:2026" not in visual, visual


def test_the_visual_order_is_still_right_to_left_for_an_arabic_paragraph():
    assert paragraph_is_rtl("أمر شراء PO-2026-00012") is True
    visual = _visual("أمر شراء PO-2026-00012")
    assert visual.startswith("PO-2026-00012"), visual


def test_an_english_line_is_untouched():
    assert _visual("Total 12,500.00 EGP") == "Total 12,500.00 EGP"
