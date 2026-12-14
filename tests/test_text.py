"""Text nodes: whitespace, fonts, baseline shifts and tspans."""

import pytest
from reportlab.lib import colors
from reportlab.pdfbase.pdfmetrics import stringWidth

from tests.utils import (
    drawing_from_svg,
)


class TestTextNode:
    def test_space_preservation(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267">
              <text style="fill:#000000; stroke:none; font-size:28;">
                <tspan>TITLE    1</tspan>
                <tspan x="-10.761" y="33.487">Subtitle</tspan>
              </text>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        # By default, only two tspans produce String objects + 1 for the space
        # *between tspans, the start/end spaces/newlines are ignored.
        assert len(main_group.contents[0].contents) == 3
        assert main_group.contents[0].contents[0].text == "TITLE 1"

        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267" xml:space="preserve">
              <text style="fill:#000000; stroke:none; font-size:28;">
                <tspan>TITLE    1</tspan>
                <tspan x="-10.761" y="33.487">Subtitle</tspan>
              </text>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        assert main_group.contents[0].contents[0].text == "     "
        assert main_group.contents[0].contents[1].text == "TITLE    1"

        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267">
              <text style="fill:#000000; stroke:none; font-size:28;">
                <tspan>TITLE    1</tspan>
                <tspan x="-10.761" y="33.487">Subtitle</tspan>
              </text>
              <text xml:space="preserve">  with   spaces </text>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        # xml:space can be overriden per text node
        assert main_group.contents[0].contents[0].text == "TITLE 1"
        assert main_group.contents[1].contents[0].text == "  with   spaces "

    def test_font_shorthand(self):
        """The CSS `font` shorthand sets style, weight, size and family (#343)."""
        drawing = drawing_from_svg(
            """
            <svg viewBox="0 0 240 40" xmlns="http://www.w3.org/2000/svg">
              <style>
                text  { font: italic 12px serif; }
                tspan { font: bold 10px/1.2 sans-serif; fill: red; }
              </style>
              <text x="10" y="30">You are <tspan>not</tspan> a banana!</text>
              <text style="font: bold 20px monospace; font-size: 8px">x</text>
            </svg>
        """
        )
        strings = drawing.contents[0].contents[0].contents
        assert [(s.text, s.fontName, s.fontSize) for s in strings] == [
            ("You are ", "Times-Italic", 12),
            ("not", "Helvetica-Bold", 10),
            (" a banana!", "Times-Italic", 12),
        ]
        assert strings[1].fillColor == colors.red
        # A longhand after the shorthand still wins.
        last = drawing.contents[0].contents[1].contents[0]
        assert (last.fontName, last.fontSize) == ("Courier-Bold", 8)

    def test_font_size_keywords(self):
        """CSS font-size keywords are sizes, in the attribute and the shorthand."""
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <text font-size="medium">x</text>
              <text font-size="large">x</text>
              <text style="font-size: xx-small">x</text>
              <text style="font: bold x-large serif">x</text>
              <text font-size="larger">x</text>
            </svg>
        """
        )
        sizes = [text.contents[0].fontSize for text in drawing.contents[0].contents]
        assert sizes == [16, 18, 9, 24, 16 * 1.2]

    def test_invalid_font_shorthand_is_ignored(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <text style="font-size: 20px; font: bold">x</text>
            </svg>
        """
        )
        string = drawing.contents[0].contents[0].contents[0]
        assert (string.fontName, string.fontSize) == ("Helvetica", 20)

    def test_relative_font_size_uses_parent_font_size(self):
        """Percent and em font sizes are relative to the parent's font size."""
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <g font-size="20">
                <text x="10" y="50">a<tspan style="font-size:70%">b</tspan><tspan
                      font-size="2em">c<tspan font-size="50%">d</tspan></tspan></text>
                <text x="10" y="80" font-size="150%">e</text>
              </g>
            </svg>
        """
        )
        texts = drawing.contents[0].contents[0].contents
        sizes = {s.text: s.fontSize for text in texts for s in text.contents}
        assert sizes == {"a": 20, "b": 14, "c": 40, "d": 20, "e": 30}

    def test_relative_font_size_keywords_use_parent_font_size(self):
        """``larger`` and ``smaller`` scale the parent's font size."""
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <g font-size="20">
                <text x="10" y="50">a<tspan font-size="larger">b</tspan><tspan
                      font-size="smaller">c</tspan></text>
              </g>
            </svg>
        """
        )
        texts = drawing.contents[0].contents[0].contents
        sizes = {s.text: s.fontSize for text in texts for s in text.contents}
        assert sizes["a"] == 20
        assert abs(sizes["b"] - 24) < 1e-9
        assert abs(sizes["c"] - 20 / 1.2) < 1e-9

    @pytest.mark.parametrize("value", ["abc", "12 px", "1.2.3", "x%"])
    def test_invalid_font_size_is_inherited(self, value):
        """An invalid font size is ignored and the size of the parent is used."""
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <g font-size="20">
                <text x="10" y="50" font-size="{value}">a<tspan
                      font-size="{value}">b</tspan></text>
                <g font-size="{value}"><text x="10" y="80">c</text></g>
              </g>
            </svg>
        """
        )
        sizes = {}

        def collect(item):
            if hasattr(item, "contents"):
                for child in item.contents:
                    collect(child)
            else:
                sizes[item.text] = item.fontSize

        collect(drawing)
        assert sizes == {"a": 20, "b": 20, "c": 20}

    def test_invalid_font_size_of_the_root_svg(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"
                 font-size="abc">
              <text x="10" y="50" font-size="2rem">a</text>
            </svg>
        """
        )
        string = drawing.contents[0].contents[0].contents[0]
        assert string.fontSize == 32

    def test_baseline_shift_sources_and_units(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <style>.up { baseline-shift: super }</style>
              <text x="10" y="50" font-size="20">a<tspan
                    style="baseline-shift: sub">b</tspan><tspan
                    baseline-shift="50%">c</tspan><tspan
                    class="up">d<tspan>e</tspan>f</tspan>g</text>
            </svg>
        """
        )
        strings = drawing.contents[0].contents[0].contents
        # The text group is flipped, so a String's y is minus its baseline.
        baselines = {s.text: -s.y for s in strings}
        assert baselines == {
            "a": 50,
            "b": 60,  # sub: half the font size down
            "c": 40,  # 50% of the font size up
            "d": 40,  # super from a <style> rule
            "e": 40,  # nested in the shifted tspan
            "f": 40,  # tail text inside the shifted tspan
            "g": 50,
        }

    @pytest.mark.parametrize(
        "value", ["x", "x%", "1 2", "%", "nan", "1e999", "-1e999", "nan%"]
    )
    def test_invalid_baseline_shift_is_ignored(self, value):
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <text x="10" y="50" font-size="20">a<tspan
                    baseline-shift="{value}">b</tspan>c</text>
            </svg>
        """
        )
        strings = drawing.contents[0].contents[0].contents
        assert {s.text: -s.y for s in strings} == {"a": 50, "b": 50, "c": 50}

    @pytest.mark.parametrize("value", ["SUB", "Sub", " sub "])
    def test_baseline_shift_keyword_in_any_case(self, value):
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <text x="10" y="50" font-size="20">a<tspan
                    baseline-shift="{value}">b</tspan>c</text>
            </svg>
        """
        )
        strings = drawing.contents[0].contents[0].contents
        assert {s.text: -s.y for s in strings} == {"a": 50, "b": 60, "c": 50}

    def test_baseline_shift_is_not_inherited_from_group(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <g baseline-shift="super">
                <text x="10" y="50" font-size="20">a<tspan>b</tspan></text>
              </g>
            </svg>
        """
        )
        strings = drawing.contents[0].contents[0].contents[0].contents
        assert {s.text: -s.y for s in strings} == {"a": 50, "b": 50}

    def test_tspan_position(self):
        """
        The x/y positions of a tspan are either relative to the current text
        position, or can be absoluted by specifying the x/y attributes.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267">
              <text x="10" y="20" style="fill:#000000; stroke:none; font-size:28;">
                The start
                <tspan>TITLE 1</tspan>
                <!-- x position relative to current text position
                     y position offset in em -->
                <tspan dy="1.3em">(after title)</tspan>
                <!-- absolute position -->
                <tspan x="16.75" y="33.487">Subtitle</tspan>
                <!-- absolute position + shifting -->
                <tspan x="10" y="20" dx="3em" dy="1.5em">Complete</tspan>
                The end
              </text>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        assert main_group.contents[0].contents[0].x == 10
        assert main_group.contents[0].contents[0].y == -20
        assert main_group.contents[0].contents[0].text == "The start "
        assert main_group.contents[0].contents[1].x > 10
        assert main_group.contents[0].contents[1].text == "TITLE 1"
        assert main_group.contents[0].contents[2].text == " "
        assert main_group.contents[0].contents[3].y == -20 - (1.3 * 28)
        assert main_group.contents[0].contents[3].text == "(after title)"
        assert main_group.contents[0].contents[4].text == " "
        assert main_group.contents[0].contents[5].x == 16.75
        assert main_group.contents[0].contents[5].y == -33.487
        assert main_group.contents[0].contents[5].text == "Subtitle"
        assert main_group.contents[0].contents[6].text == " "
        assert main_group.contents[0].contents[7].x == 10 + (3 * 28)
        assert main_group.contents[0].contents[7].y == -20 - (1.5 * 28)
        assert main_group.contents[0].contents[7].text == "Complete"
        assert main_group.contents[0].contents[8].text == " The end"


class TestTextAnchor:
    @pytest.mark.parametrize(("anchor", "factor"), [("middle", 0.5), ("end", 1)])
    def test_text_split_by_tspan_is_anchored_as_a_whole(self, anchor, factor):
        """Each part of the text was anchored at its own start."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <text x="100" y="50" font-family="Helvetica" font-size="10"
                    text-anchor="{anchor}">ab<tspan dx="5">cd</tspan>ef</text>
            </svg>
        """
        )
        strings = drawing.contents[0].contents[0].contents
        width = stringWidth("abcdef", "Helvetica", 10) + 5
        start = 100 - width * factor
        assert [s.textAnchor for s in strings] == ["start"] * 3
        assert [s.x for s in strings] == pytest.approx(
            [
                start,
                start + stringWidth("ab", "Helvetica", 10) + 5,
                start + stringWidth("abcd", "Helvetica", 10) + 5,
            ]
        )

    def test_tspan_with_its_own_position_is_anchored_alone(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <text text-anchor="middle"><tspan x="100" y="20">first</tspan><tspan
                    x="100" y="40">second</tspan></text>
            </svg>
        """
        )
        strings = drawing.contents[0].contents[0].contents
        assert [(s.x, s.textAnchor) for s in strings] == [(100, "middle")] * 2


class TestHiddenText:
    def strings(self, content):
        drawing = drawing_from_svg(
            f"""<svg width="100" height="100">
              <style>.off {{ display: none; }}</style>
              <text x="5" y="50" font-size="16">{content}</text>
            </svg>"""
        )
        text_group = drawing.contents[0].contents[0]
        return [(string.text, round(string.x, 2)) for string in text_group.contents]

    @pytest.mark.parametrize(
        "hide",
        [
            'display="none"',
            'style="display: none"',
            'class="off"',
            'display="none" x="60" dx="3"',
        ],
    )
    def test_tspan_not_displayed_takes_no_space(self, hide):
        content = f"AA<tspan {hide}>M<tspan>MM</tspan>M</tspan>BB"
        assert self.strings(content) == self.strings("AA<tspan></tspan>BB")

    @pytest.mark.parametrize(
        "hide",
        [
            'visibility="hidden"',
            'visibility="collapse"',
            'style="visibility: hidden"',
        ],
    )
    def test_hidden_tspan_keeps_its_space(self, hide):
        shown = self.strings("AA<tspan>MM<tspan>M</tspan></tspan>BB")
        hidden = self.strings(f"AA<tspan {hide}>MM<tspan>M</tspan></tspan>BB")
        assert hidden == [shown[0], shown[-1]]

    @pytest.mark.parametrize(
        "content",
        [
            "a <tspan> b </tspan> c",
            "a<tspan> </tspan> <tspan> b </tspan><tspan> c</tspan>",
            "\n  <tspan> a </tspan>\n  <tspan> b </tspan>\n  c",
        ],
    )
    def test_space_collapses_across_tspans(self, content):
        assert "".join(text for text, _ in self.strings(content)) == "a b c"

    def test_visible_tspan_in_a_hidden_one(self):
        content = (
            'AA<tspan visibility="hidden">MM'
            '<tspan visibility="visible">CC</tspan></tspan>BB'
        )
        assert [text for text, _ in self.strings(content)] == ["AA", "CC", "BB"]

    def test_hidden_tspan_with_a_list_of_positions(self):
        content = 'AA<tspan visibility="hidden" dx="1 2 3">MMM</tspan>BB'
        assert [text for text, _ in self.strings(content)] == ["AA", "BB"]


def _first_string(shape):
    while hasattr(shape, "contents"):
        shape = shape.contents[0]
    return shape


@pytest.mark.parametrize(
    "attrs, parent, alpha",
    [
        ('fill-opacity="0.4"', "", 0.4),
        ('opacity="0.4"', "", 0.4),
        ('fill-opacity="40%"', "", 0.4),
        ('fill-opacity="0.5" opacity="0.5"', "", 0.25),
        ('fill="rgba(255, 0, 0, 0.5)" opacity="0.5"', "", 0.25),
        ("", 'fill-opacity="0.4"', 0.4),
        ("", 'opacity="0.4"', 0.4),
        ("", "", 1),
        ('fill-opacity="nan"', "", 1),
        ('fill-opacity="nan%"', "", 1),
        ('opacity="nan"', "", 1),
        ('fill-opacity="nan" opacity="0.5"', "", 0.5),
        ("", 'opacity="nan"', 1),
    ],
)
def test_text_opacity_is_in_the_alpha_of_its_fill(attrs, parent, alpha):
    fill = "" if "fill=" in attrs else 'fill="red"'
    drawing = drawing_from_svg(
        f"""
        <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
          <g {parent}><text x="10" y="50" font-size="20" {fill} {attrs}>Ab</text></g>
        </svg>
        """
    )
    string = _first_string(drawing)
    assert string.text == "Ab"
    assert string.fillColor.alpha == pytest.approx(alpha)


def test_tspan_opacity_is_in_the_alpha_of_its_fill():
    drawing = drawing_from_svg(
        """
        <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
          <text x="10" y="50" font-size="20" fill="red">A
            <tspan fill-opacity="0.3">B</tspan></text>
        </svg>
        """
    )
    strings = []

    def collect(shape):
        if hasattr(shape, "contents"):
            for child in shape.contents:
                collect(child)
        else:
            strings.append(shape)

    collect(drawing)
    assert [(s.text.strip(), round(s.fillColor.alpha, 2)) for s in strings] == [
        ("A", 1),
        ("B", 0.3),
    ]
