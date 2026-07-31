"""The printed manual page label ("3-20" Kawasaki chapter-page style) extracted
from a PDF page's footer text, so the answer can cite the page number a technician
actually SEES on the page — not the physical PDF page index.
"""
from engines.error_table import _page_label


def test_extracts_standalone_footer_label():
    # the footer is a line that IS just the chapter-page token
    assert _page_label("some body text\nmore text\n3-20") == "3-20"
    assert _page_label("intro\n1-43\n") == "1-43"
    assert _page_label("  2-71  ") == "2-71"


def test_takes_the_last_standalone_label():
    # a page may mention earlier tokens in body; the FOOTER (last standalone) wins
    assert _page_label("see 1-10 above\nbody\n3-69") == "3-69"


def test_ignores_toc_embedded_numbers():
    # table-of-contents lines have the token embedded in a longer line → NOT a label
    toc = "3.4. ERROR EXPLANATION ............ 15\n3.4.1. AS ERROR ......... 16"
    assert _page_label(toc) == ""


def test_blank_when_no_label():
    assert _page_label("just prose with no page footer") == ""
    assert _page_label("") == ""
