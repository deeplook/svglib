"""Attribute converters (colors, lengths, transforms), style sheets."""

import io
import logging
import math
import time
from typing import Any

import pytest
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import (
    Group,
    Path,
    Polygon,
    Rect,
    String,
)
from reportlab.lib import colors
from reportlab.lib.units import cm, inch
from reportlab.pdfgen.canvas import FILL_EVEN_ODD, FILL_NON_ZERO

from svglib import svglib
from tests.utils import (
    check_mapping,
    drawing_from_svg,
    minimal_svg_node,
    rect_radii,
)


def force_cmyk(rgb: Any) -> Any:
    c, m, y, k = colors.rgb2cmyk(rgb.red, rgb.green, rgb.blue)
    return colors.CMYKColor(c, m, y, k, alpha=rgb.alpha)


class TestColorAttrConverter:
    "Testing color attribute conversion."

    def test_0(self):
        "Test color attribute conversion."

        mapping = (
            ("red", colors.red),
            ("#ff0000", colors.red),
            ("#ff000055", colors.Color(1, 0, 0, 1 / 3)),
            ("#f00", colors.red),
            ("#f00f", colors.red),
            ("rgb(100%,50%,10%)", colors.Color(1, 128 / 255, 26 / 255, 1)),
            ("rgb(255, 0, 0)", colors.red),
            ("rgba(255, 255, 128, .5)", colors.Color(1, 1, 128 / 255, 0.5)),
            ("fuchsia", colors.Color(1, 0, 1, 1)),
            ("slategrey", colors.HexColor(0x708090)),
            ("transparent", colors.Color(0, 0, 0, 0)),
            ("whatever", None),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertColor, mapping)
        assert len(failed) == 0

    def test_color_keywords_ignore_case(self):
        "Color keywords and function names are ASCII case-insensitive, as in CSS."

        mapping = (
            ("Red", colors.red),
            ("WHITE", colors.white),
            ("SlateGrey", colors.HexColor(0x708090)),
            ("Transparent", colors.Color(0, 0, 0, 0)),
            ("RGB(255, 0, 0)", colors.red),
            ("Rgba(255, 255, 128, .5)", colors.Color(1, 1, 128 / 255, 0.5)),
            ("currentcolor", "currentColor"),
            ("CURRENTCOLOR", "currentColor"),
            ("None", None),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertColor, mapping)
        assert len(failed) == 0

    def test_current_color_ignores_case(self):
        "fill and stroke use the color property for currentColor in any case."

        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <g color="red">
                <rect width="10" height="10" fill="currentcolor"/>
                <rect width="10" height="10" fill="CURRENTCOLOR" stroke="CurrentColor"/>
                <rect width="10" height="10" style="fill: currentColor !important"/>
              </g>
            </svg>
        """
        )
        rects = drawing.contents[0].contents[0].contents
        assert [r.fillColor for r in rects] == [colors.red] * 3
        assert rects[1].strokeColor == colors.red

    @pytest.mark.parametrize(
        "body, expected",
        [
            # as Figma and VS Code write colors that a theme can change
            pytest.param(
                '<rect width="10" height="10" fill="var(--fill-0, #ff0000)"/>',
                colors.red,
                id="fallback",
            ),
            pytest.param(
                '<rect width="10" height="10" fill="var(--c, rgb(255, 0, 0))"/>',
                colors.red,
                id="fallback-function",
            ),
            pytest.param(
                '<g style="--c: lime">'
                '<rect width="10" height="10" fill="var(--c, red)"/></g>',
                colors.lime,
                id="custom-property-of-a-group",
            ),
            pytest.param(
                '<g style="--a: var(--b, lime)">'
                '<rect width="10" height="10" fill="var(--a)"/></g>',
                colors.lime,
                id="nested-custom-property",
            ),
            # the fallback of a var() whose property is set is not read
            pytest.param(
                '<g style="--t: lime"><rect width="10" height="10" '
                'fill="var(--t, rgb(var(--missing), 0, 0))"/></g>',
                colors.lime,
                id="fallback-not-read",
            ),
            pytest.param(
                '<g style="--a: var(--b); --b: var(--a)">'
                '<rect width="10" height="10" fill="var(--a, red)"/></g>',
                colors.red,
                id="cycle",
            ),
            # a var() that is invalid is as if the property was not set
            pytest.param(
                '<g fill="blue">'
                '<rect width="10" height="10" fill="var(--undefined)"/></g>',
                colors.blue,
                id="invalid-inherits",
            ),
            pytest.param(
                '<g fill="blue"><rect width="10" height="10" fill="var(--c, red"/></g>',
                colors.blue,
                id="unclosed",
            ),
            pytest.param(
                '<g fill="blue"><rect width="10" height="10" fill="var(c, red)"/></g>',
                colors.blue,
                id="not-a-custom-property",
            ),
        ],
    )
    def test_var_function(self, body, expected):
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              {body}
            </svg>
        """
        )
        rect = drawing.contents[0]
        while hasattr(rect, "contents"):
            rect = rect.contents[0]
        assert rect.fillColor == expected

    @pytest.mark.parametrize(
        "fill, expected",
        [
            # the value is invalid: the fallback, or else the inherited fill
            ("var(--a0, red)", colors.red),
            ("var(--a0)", colors.blue),
        ],
    )
    def test_var_function_with_fan_out_is_limited(self, fill, expected):
        "Custom properties that use the next one 4 times each would take 4**16 steps."

        levels = 16
        custom_properties = "; ".join(
            f"--a{i}: " + " ".join([f"var(--a{i + 1})"] * 4) for i in range(levels)
        )
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <g fill="blue" style="{custom_properties}; --a{levels}: lime">
                <rect width="10" height="10" fill="{fill}"/>
              </g>
            </svg>
        """
        )
        rect = drawing.contents[0].contents[0].contents[0]
        assert rect.fillColor == expected

    def test_var_function_with_long_result_is_limited(self):
        "A result over the length limit is invalid, whatever the number of var()."

        big = "x" * 60_000
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <g fill="blue" style="--big: {big}">
                <rect width="10" height="10" fill="var(--big) var(--big)"/>
              </g>
            </svg>
        """
        )
        rect = drawing.contents[0].contents[0].contents[0]
        assert rect.fillColor == colors.blue

    def test_var_function_with_a_long_custom_property_referenced_often(self):
        "A custom property is resolved once, however many times it is referenced."

        import time

        fallback = " " * 90_000
        references = " ".join(["var(--p)"] * 1000)
        svg = f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <g fill="blue" style="--p: var(--zz, {fallback})">
                <rect width="10" height="10" fill="{references}"/>
              </g>
            </svg>
        """
        started = time.perf_counter()
        drawing = drawing_from_svg(svg)
        assert time.perf_counter() - started < 1
        # every reference is empty, so the value is invalid and the fill is inherited
        rect = drawing.contents[0].contents[0].contents[0]
        assert rect.fillColor == colors.blue

    def test_var_function_custom_property_cached_across_elements(self, monkeypatch):
        """A custom property is resolved once per document across all references."""
        from io import BytesIO

        from svglib.svglib import SvgRenderer, load_svg_file

        padding = " " * 1000
        rects = "".join(
            '<rect width="10" height="10" fill="var(--p)"/>' for _ in range(50)
        )
        svg = f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <g style="--p: var(--zz,{padding}lime)">
                {rects}
              </g>
            </svg>
        """.encode()

        renderer = SvgRenderer("")
        orig_substitute = renderer.attrConverter._substitute_var
        resolved_prop_calls = 0

        def counting_substitute(svgNode, value, depth=0, expansion=None):
            nonlocal resolved_prop_calls
            if depth > 0 and value.startswith("var(--zz,"):
                resolved_prop_calls += 1
            return orig_substitute(svgNode, value, depth, expansion)

        monkeypatch.setattr(
            renderer.attrConverter, "_substitute_var", counting_substitute
        )
        drawing = renderer.render(load_svg_file(BytesIO(svg)))

        assert resolved_prop_calls == 1
        rendered_rects = drawing.contents[0].contents[0].contents
        assert len(rendered_rects) == 50
        assert all(r.fillColor == colors.lime for r in rendered_rects)
        assert renderer.attrConverter._resolved_vars == {}

    def test_var_function_budget_failure_is_not_kept_for_other_elements(
        self, monkeypatch
    ):
        """An element that uses up its replacements does not make a property
        invalid for the elements that come later."""
        monkeypatch.setattr(svglib, "_MAX_VAR_REPLACEMENTS", 30)
        filler = " ".join(f"var(--v{i})" for i in range(29))
        fillers = "".join(f"--v{i}: 0;" for i in range(29))
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <g style="{fillers}--a: 1;--b: 2;--p: var(--a)var(--b)">
                <rect width="5" height="5" stroke="red"
                      stroke-width="{filler} var(--p)"/>
                <rect width="5" height="5" stroke="red" stroke-width="var(--p)"/>
              </g>
            </svg>
            """
        )
        group = drawing.contents[0].contents[0]
        widths = [shape.strokeWidth for shape in group.contents]
        # the first one needs 29 + 3 replacements, over the 30 allowed, so it is
        # invalid; the second one needs 3, and --p is "12"
        assert widths[1] == 12
        assert widths[0] != 12

    def test_var_function_with_stylesheet_custom_properties(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <style>
                .theme { --c: lime; }
                .a { fill: var(--c, red); stroke: var(--s, blue); }
              </style>
              <g class="theme"><rect class="a" width="10" height="10"/></g>
              <rect class="a" width="10" height="10"/>
            </svg>
        """
        )
        group, rect = drawing.contents[0].contents
        assert group.contents[0].fillColor == colors.lime
        assert rect.fillColor == colors.red
        assert rect.strokeColor == colors.blue

    @pytest.mark.parametrize(
        "color", ['style="color: red !important"', 'color="red !important"']
    )
    def test_current_color_with_important_color(self, color, caplog):
        "A color property marked !important is still read for currentColor."

        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <g {color}>
                <rect width="10" height="10" fill="currentColor"/>
                <rect width="10" height="10" fill="none" stroke="CurrentColor"/>
              </g>
            </svg>
        """
        )
        rects = drawing.contents[0].contents[0].contents
        assert rects[0].fillColor == colors.red
        assert rects[1].strokeColor == colors.red
        assert "Can't handle color" not in caplog.text

    def test_current_color_without_color_property_is_black(self):
        "Without a color property, currentColor is black, as in browsers."

        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"
                 fill="none" stroke="currentColor" stroke-width="2">
              <rect width="10" height="10"/>
              <rect width="10" height="10" fill="currentColor" stroke="none"/>
              <g color="red">
                <rect width="10" height="10"/>
              </g>
            </svg>
        """
        )
        rects = drawing.contents[0].contents
        assert rects[0].strokeColor == colors.black
        assert rects[0].fillColor is None
        assert rects[1].fillColor == colors.black
        assert rects[1].strokeColor is None
        assert rects[2].contents[0].strokeColor == colors.red

    def test_css_named_colors_missing_in_reportlab(self):
        "CSS named colors that ReportLab lacks or defines differently."

        mapping = (
            ("rebeccapurple", colors.HexColor(0x663399)),
            ("lightgray", colors.HexColor(0xD3D3D3)),
            ("LightGray", colors.HexColor(0xD3D3D3)),
            ("darkseagreen", colors.HexColor(0x8FBC8F)),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertColor, mapping)
        assert len(failed) == 0

    def test_hsl_hue_with_angle_unit(self):
        "The hue of hsl() may have a deg, grad, rad or turn unit, as in CSS Color 4."

        mapping = (
            ("hsl(120deg, 100%, 50%)", colors.Color(0, 1, 0, 1)),
            ("HSL(120DEG, 100%, 50%)", colors.Color(0, 1, 0, 1)),
            ("hsl(0.5turn, 100%, 50%)", colors.Color(0, 1, 1, 1)),
            ("hsl(200grad, 100%, 50%)", colors.Color(0, 1, 1, 1)),
            ("hsla(240deg, 100%, 50%, 0.5)", colors.Color(0, 0, 1, 0.5)),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertColor, mapping)
        assert len(failed) == 0

    @pytest.mark.parametrize(
        "value, expected",
        [
            # as in the social preview images of react-window
            pytest.param("oklch(70% 0.2 50)", (0.985, 0.433, 0.0, 1), id="oklch"),
            pytest.param("oklab(0.5 0.1 -0.1)", (0.505, 0.272, 0.602, 1), id="oklab"),
            pytest.param("OKLCH(60% 0.2 30DEG)", (0.872, 0.242, 0.175, 1), id="case"),
            pytest.param("oklch(60% 0.2 0.25turn)", (0.683, 0.458, 0.0, 1), id="turn"),
            pytest.param("oklch(60% 0.2 1.2rad)", (0.788, 0.374, 0.0, 1), id="rad"),
            pytest.param(
                "oklch(60% 0.2 90 / 50%)", (0.683, 0.458, 0.0, 0.5), id="alpha"
            ),
            # L of 0 and 1 are black and white, and "none" is 0
            pytest.param("oklch(0 0.2 50)", (0, 0, 0, 1), id="black"),
            pytest.param("oklch(100% 0.2 50)", (1, 1, 1, 1), id="white"),
            pytest.param("oklch(none none none)", (0, 0, 0, 1), id="none"),
            # a lightness is clamped to 0-1, a chroma to 0 or more
            pytest.param("oklch(150% 0.2 50)", (1, 1, 1, 1), id="clamped-lightness"),
            pytest.param(
                "oklch(70% -1 50)", (0.62, 0.62, 0.62, 1), id="negative-chroma"
            ),
        ],
    )
    def test_oklab_and_oklch_colors(self, value, expected):
        color = svglib.Svg2RlgAttributeConverter().convertColor(value)
        assert (color.red, color.green, color.blue, color.alpha) == pytest.approx(
            expected, abs=0.01
        )

    @pytest.mark.parametrize(
        "value, expected",
        [
            # the values of Chrome's computed colors
            pytest.param("hwb(120 20% 30%)", (0.2, 0.7, 0.2, 1), id="hwb"),
            pytest.param("hwb(120 0% 0%)", (0, 1, 0, 1), id="pure-hue"),
            pytest.param("HWB(120DEG 20 30)", (0.2, 0.7, 0.2, 1), id="case-numbers"),
            pytest.param("hwb(0.5turn 10% 10%)", (0.1, 0.9, 0.9, 1), id="turn"),
            pytest.param("hwb(200grad 25% 25%)", (0.25, 0.75, 0.75, 1), id="grad"),
            pytest.param("hwb(-120 10% 10%)", (0.1, 0.1, 0.9, 1), id="negative-hue"),
            pytest.param("hwb(210 15% 40% / 0.8)", (0.15, 0.38, 0.6, 0.8), id="alpha"),
            pytest.param("hwb(120 20% 30% / 50%)", (0.2, 0.7, 0.2, 0.5), id="percent"),
            pytest.param("hwb(none 20% 30%)", (0.7, 0.2, 0.2, 1), id="none"),
            # W + B of 100% or more is the gray W / (W + B)
            pytest.param("hwb(120 30% 80%)", (0.273, 0.273, 0.273, 1), id="gray"),
            pytest.param("hwb(120 60% 60%)", (0.5, 0.5, 0.5, 1), id="gray-half"),
            # the values are clamped
            pytest.param("hwb(120 150% 0%)", (1, 1, 1, 1), id="clamped-whiteness"),
            pytest.param("hwb(120 -10% 10%)", (0, 0.9, 0, 1), id="clamped-negative"),
            pytest.param(
                "hwb(120 20% 30% / 2)", (0.2, 0.7, 0.2, 1), id="clamped-alpha"
            ),
        ],
    )
    def test_hwb_colors(self, value, expected):
        color = svglib.Svg2RlgAttributeConverter().convertColor(value)
        assert (color.red, color.green, color.blue, color.alpha) == pytest.approx(
            expected, abs=0.01
        )

    @pytest.mark.parametrize(
        "value",
        ["hwb(120 20%)", "hwb(abc 20% 30%)", "hwb(120,20%,30%)", "hwb(120 nan 30%)"],
    )
    def test_invalid_hwb_colors(self, value, caplog):
        assert svglib.Svg2RlgAttributeConverter().convertColor(value) is None
        assert "Can't handle color" in caplog.text

    @pytest.mark.parametrize(
        "value",
        ["oklch(60% 0.2)", "oklab(abc 0 0)", "oklch(60% nan 30)", "oklch(60% 0.2 x)"],
    )
    def test_invalid_oklab_and_oklch_colors(self, value, caplog):
        assert svglib.Svg2RlgAttributeConverter().convertColor(value) is None
        assert "Can't handle color" in caplog.text

    def test_light_dark_color(self):
        "light-dark() is its light color, as in draw.io exports."

        mapping = (
            (
                "light-dark(rgb(99, 222, 23), rgb(237, 237, 237))",
                colors.HexColor(0x63DE17),
            ),
            ("Light-Dark(#00f, white)", colors.HexColor(0x0000FF)),
            ("light-dark(hsl(120, 100%, 50%), red)", colors.HexColor(0x00FF00)),
            ("light-dark(red)", colors.HexColor(0xFF0000)),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertColor, mapping)
        assert len(failed) == 0
        assert ac.convertColor("light-dark(currentColor, red)") == "currentColor"

    def test_1(self):
        "Test color attribute conversion to CMYK"

        mapping = (
            ("red", force_cmyk(colors.red)),
            ("#ff0000", force_cmyk(colors.red)),
            ("#f00", force_cmyk(colors.red)),
            ("rgb(100%,0%,0%)", force_cmyk(colors.red)),
            ("rgb(255, 0, 0)", force_cmyk(colors.red)),
            ("rgb(0,255, 0)", force_cmyk(colors.Color(0, 1, 0))),
            ("rgb(0, 0, 255)", force_cmyk(colors.Color(0, 0, 1))),
        )
        ac = svglib.Svg2RlgAttributeConverter(color_converter=force_cmyk)
        failed = check_mapping(ac.convertColor, mapping)
        assert len(failed) == 0


class TestLengthAttrConverter:
    "Testing length attribute conversion."

    def test_length_conversion(self):
        "Test length attribute conversion."

        mapping = (
            ("0", 0),
            ("316", 316),
            ("-316", -316),
            ("-3.16", -3.16),
            ("-1e-2", -0.01),
            ("1e-5", 1e-5),
            ("1e1cm", 10 * cm / 0.75),
            ("1e1in", 10 * inch / 0.75),
            ("-8e-2cm", (-8e-2) * cm / 0.75),
            ("20px", 20),
            ("20pt", 20 * (96 / 72)),
            ("1.5em", 16 * 1.5),
            ("10.5mm", 10.5 * (cm * 0.1) / 0.75),
            ("3, 5 -7", [3, 5, -7]),
            ("2pt  12pt", [2 * (96 / 72), 12 * (96 / 72)]),
            ("10 20 30", [10.0, 20.0, 30.0]),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertLength, mapping)
        assert len(failed) == 0
        assert ac.convertLength("1.5em", em_base=16.5) == 24.75

    def test_bare_number_equals_px(self):
        "Bare numbers and px units must produce identical lengths (issue #439)."
        ac = svglib.Svg2RlgAttributeConverter()
        # In user-unit space, "N" and "Npx" are the same (SVG spec §5.9.2).
        assert ac.convertLength("13") == ac.convertLength("13px")
        assert ac.convertLength("100") == ac.convertLength("100px")
        assert ac.convertLength("0.5") == ac.convertLength("0.5px")
        # convertLengthToPt must be consistent too (used for font-size).
        assert ac.convertLengthToPt("13") == ac.convertLengthToPt("13px")

    def test_font_size_bare_number_vs_px(self):
        "font-size='N' and font-size='Npx' must produce the same fontSize (issue #439)."
        svg_tmpl = """<svg xmlns="http://www.w3.org/2000/svg"
                          width="200" height="50" viewBox="0 0 200 50">
            <text font-size="{fs}">x</text>
        </svg>"""
        import io

        from lxml import etree

        def font_size_for(fs_attr):
            root = etree.parse(
                io.BytesIO(svg_tmpl.format(fs=fs_attr).encode())
            ).getroot()
            drawing = svglib.SvgRenderer("").render(root)
            # Walk into the drawing to find the first String object.
            group = drawing.contents[0]
            while hasattr(group, "contents"):
                group = group.contents[0]
            return group.fontSize

        assert font_size_for("13") == font_size_for("13px")
        assert font_size_for("24") == font_size_for("24px")

    def test_percentage_conversion(self):
        "Test percentage length attribute conversion."

        ac = svglib.Svg2RlgAttributeConverter()
        ac.set_box(svglib.Box(0, 0, 50, 150))
        # Percentages depend on current viewport and type of attribute
        length = ac.convertLength("1e1%", attr_name="width")
        assert length == 5
        length = ac.convertLength("1e1%", attr_name="height")
        assert length == 15
        # A radius and a stroke-width are a part of the normalized diagonal
        diagonal = math.sqrt((50**2 + 150**2) / 2)
        for name in ("r", "stroke-width"):
            assert ac.convertLength("10%", attr_name=name) == pytest.approx(
                diagonal / 10
            )
        assert ac.convertLength("10%", attr_name="rx") == 5
        assert ac.convertLength("10%", attr_name="ry") == 15

    def test_percentage_of_radius_and_stroke_width_in_a_drawing(self):
        drawing = svglib.svg2rlg(
            io.BytesIO(
                b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50">'
                b'<circle cx="50" cy="25" r="10%" stroke="red" stroke-width="5%"/>'
                b'<rect width="100" height="40" rx="10%" ry="20%"/></svg>'
            )
        )
        circle, rect = drawing.contents[0].contents
        diagonal = math.sqrt((200**2 + 50**2) / 2)
        assert circle.r == pytest.approx(diagonal / 10)
        assert circle.strokeWidth == pytest.approx(diagonal / 20)
        assert rect_radii(rect) == pytest.approx((20, 10))

    @pytest.mark.parametrize(
        "svg, expected",
        [
            ('<rect width="5" height="5" stroke="red" stroke-width="-2"/>', 1),
            (
                '<g stroke-width="3"><rect width="5" height="5" stroke="red" '
                'stroke-width="-2"/></g>',
                3,
            ),
            (
                '<rect width="5" height="5" stroke="red" style="stroke-width: -2"/>',
                1,
            ),
            ('<rect width="5" height="5" stroke="red" stroke-width="2"/>', 2),
            (
                '<g stroke-width="3"><g stroke-width="-2"><rect width="5" '
                'height="5" stroke="red" stroke-width="-1"/></g></g>',
                3,
            ),
            (
                '<g stroke-width="-3"><rect width="5" height="5" stroke="red" '
                'stroke-width="-2"/></g>',
                1,
            ),
        ],
    )
    def test_negative_stroke_width_is_ignored(self, svg, expected):
        drawing = svglib.svg2rlg(
            io.BytesIO(
                (
                    '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9">'
                    f"{svg}</svg>"
                ).encode()
            )
        )
        shape = drawing.contents[0].contents[0]
        while hasattr(shape, "contents"):
            shape = shape.contents[0]
        assert shape.strokeWidth == expected

    def test_negative_stroke_width_inherits_a_percentage(self):
        drawing = svglib.svg2rlg(
            io.BytesIO(
                b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50">'
                b'<g stroke-width="5%"><line x2="10" y2="10" stroke="red" '
                b'stroke-width="-2"/></g></svg>'
            )
        )
        line = drawing.contents[0].contents[0].contents[0]
        diagonal = math.sqrt((200**2 + 50**2) / 2)
        assert line.strokeWidth == pytest.approx(diagonal / 20)

    def test_length_list_conversion(self):
        "Test length list attribute conversion."

        mapping = (
            (" 5cm 5in", [5 * cm / 0.75, 5 * inch / 0.75]),
            (" 5, 5", [5, 5]),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertLengthList, mapping)
        assert len(failed) == 0


class TestTransformAttrConverter:
    "Testing transform attribute conversion."

    @pytest.mark.parametrize("separator", ["\t", "\r", "\n"])
    def test_svg_whitespace(self, separator):
        ac = svglib.Svg2RlgAttributeConverter()
        assert ac.convertTransform(f"translate(10{separator}20)") == (
            ac.convertTransform("translate(10 20)")
        )

    @pytest.mark.parametrize(
        "value, expected",
        [
            (
                "scale(2) translate(10,20)",
                [("scale", 2.0), ("translate", (10.0, 20.0))],
            ),
            (
                "rotate(45 10 10)skewX(3)",
                [("rotate", (45.0, 10.0, 10.0)), ("skewX", 3.0)],
            ),
            ("scale(2", []),
            ("scale(2))", []),
            ("", []),
            # the units of the CSS transform property
            ("translate(10px, 20px)", [("translate", (10.0, 20.0))]),
            ("translate(10px 20)", [("translate", (10.0, 20.0))]),
            ("rotate(45deg)", [("rotate", 45.0)]),
            ("rotate(0.5turn)", [("rotate", 180.0)]),
            ("rotate(100grad)", [("rotate", 90.0)]),
            ("skewX(-20deg) skewY(1e1deg)", [("skewX", -20.0), ("skewY", 10.0)]),
        ],
    )
    def test_transform_operations(self, value, expected):
        ac = svglib.Svg2RlgAttributeConverter()
        assert ac.convertTransform(value) == expected

    def test_transform_with_a_radian_unit(self):
        ac = svglib.Svg2RlgAttributeConverter()
        ((op, angle),) = ac.convertTransform("rotate(3.141592653589793rad)")
        assert (op, angle) == ("rotate", pytest.approx(180))

    def test_long_transform_takes_linear_time(self):
        """A long transform attribute must not take time quadratic in its length.

        Each pair of brackets used to rebuild the whole string: this took over a
        minute, and 2 MB of it, which a small .svgz holds, took minutes. The limit
        is far above the time it takes now (under a second), so a slow runner
        does not fail it.
        """
        ac = svglib.Svg2RlgAttributeConverter()
        count = 400_000
        start = time.perf_counter()
        result = ac.convertTransform("scale(1)" * count)
        elapsed = time.perf_counter() - start
        assert result == [("scale", 1.0)] * count
        assert elapsed < 30

    @pytest.mark.parametrize("value", ["-3", "-3px", "-50%", "-1em"])
    def test_negative_font_size_is_ignored(self, value):
        """A negative font-size is invalid, so the size is inherited."""
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
            f'<g font-size="20"><text y="30" font-size="{value}">ab</text></g></svg>'
        )
        string = drawing.contents[0].contents[0].contents[0].contents[0]
        assert string.fontSize == 20

    def test_negative_root_font_size_is_ignored(self):
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" '
            'font-size="-20"><text y="30" font-size="2rem">ab</text></svg>'
        )
        assert drawing.contents[0].contents[0].contents[0].fontSize == 32

    @pytest.mark.parametrize(
        "attributes",
        [
            'color="blue" fill="currentColor"',
            'style="color: blue; fill: currentColor"',
            'color="currentColor" fill="currentColor"',
            'color="inherit" fill="currentColor"',
        ],
    )
    def test_current_color_of_the_element_itself(self, attributes):
        """The color property of the element wins over the one of its group."""
        own = "blue" in attributes
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
            f'<g color="{"red" if own else "blue"}">'
            f'<rect width="10" height="10" {attributes}/></g></svg>'
        )
        rect = drawing.contents[0].contents[0].contents[0]
        assert rect.fillColor == colors.blue

    @pytest.mark.parametrize("chunk", ["1", "1.", "1e1", "-1"])
    def test_long_number_takes_linear_time(self, chunk):
        """A long run of digits must not make the search for a unit backtrack."""
        ac = svglib.Svg2RlgAttributeConverter()

        def measure(count):
            value = f"rotate({chunk * count})"
            start = time.perf_counter()
            ac.convertTransform(value)
            return time.perf_counter() - start

        small = max(measure(20_000), 0.005)
        # eight times the input: about 8 times the time if linear, 64 if quadratic
        assert measure(160_000) < small * 30

    @pytest.mark.parametrize("separator", ["&#9;", "&#13;", "&#10;"])
    def test_whitespace_character_reference(self, separator):
        template = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
            '<rect width="10" height="10" transform="translate(10{}20)"/></svg>'
        )
        actual = drawing_from_svg(template.format(separator))
        expected = drawing_from_svg(template.format(" "))
        assert actual.getBounds() == pytest.approx(expected.getBounds())

    def test_0(self):
        "Test transform attribute conversion."

        mapping = (
            ("", []),
            (
                "scale(2) translate(10,-20.5)",
                [("scale", 2.0), ("translate", (10.0, -20.5))],
            ),
            (
                "scale(0.9), translate(27,40)",
                [("scale", 0.9), ("translate", (27.0, 40.0))],
            ),
            # Invalid/unsupported expressions return empty list
            ("scale(0.9), translate", []),
            ("ref(svg)", []),
            # Unbalanced parentheses used to raise IndexError
            ("scale(2", []),
            ("rotate(45", []),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.convertTransform, mapping)
        assert len(failed) == 0


class TestAttrConverter:
    "Testing multi-attribute conversion."

    def test_0(self):
        "Test multi-attribute conversion."

        mapping = (
            ("fill: black; stroke: yellow", {"fill": "black", "stroke": "yellow"}),
            # Colons and semicolons inside a value don't split it.
            (
                "fill:red;cursor:url(http://example.com/c.cur), auto",
                {"fill": "red", "cursor": "url(http://example.com/c.cur), auto"},
            ),
            (
                "mask:url(data:image/png;base64,AAAA);fill:blue",
                {"mask": "url(data:image/png;base64,AAAA)", "fill": "blue"},
            ),
            # A malformed declaration is skipped instead of raising.
            ("fill; stroke: red", {"stroke": "red"}),
        )
        ac = svglib.Svg2RlgAttributeConverter()
        failed = check_mapping(ac.parseMultiAttributes, mapping)
        assert len(failed) == 0

    def test_colon_in_style_value(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <style>
                .a { cursor: url(http://example.com/c.cur), auto; fill: blue }
              </style>
              <rect class="a" width="10" height="10"/>
              <rect width="10" height="10"
                    style="fill: red; cursor: url(http://example.com/c.cur), auto"/>
            </svg>
        """
        )
        rects = drawing.contents[0].contents
        assert rects[0].fillColor == colors.blue
        assert rects[1].fillColor == colors.red

    def test_findAttr(self):
        """
        Test various attribute peculiarities.
        """
        ac = svglib.Svg2RlgAttributeConverter()
        # Whitespace in attribute values shouldn't disturb parsing.
        node = minimal_svg_node('<rect fill=" #00A1DE\n"/>')
        assert ac.findAttr(node, "fill") == "#00A1DE"

        # Attributes starting with '-' are not supported.
        node = minimal_svg_node('<text style="-inkscape-font-specification:Arial"/>')
        assert ac.findAttr(node, "-inkscape-font-specification") == ""

    def test_findAttr_parents(self):
        ac = svglib.Svg2RlgAttributeConverter()
        rect_node = next(
            minimal_svg_node(
                '<g style="fill:#008000;stroke:#008000;"><rect style="fill:#ff0;"/></g>'
            ).iter_children()
        )
        assert ac.findAttr(rect_node, "fill") == "#ff0"
        assert ac.findAttr(rect_node, "stroke") == "#008000"

    def test_no_fill_on_shape(self):
        """
        Any shape with no fill property should set black color in rlg syntax.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="1200" height="800"
                 viewBox="0 0 36 24">
                <rect y="10" width="36" height="4"/>
            </svg>
        """
        )
        assert drawing.contents[0].contents[0].fillColor == colors.black

    def test_fillopacity(self):
        """
        The fill-opacity property set the alpha of the color.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1"
                 xmlns="http://www.w3.org/2000/svg"
                 width="660" height="480">
                <polygon id="triangle" points="0,-29.14 -25.23, 14.57 25.23, 14.57"
                         stroke="#0038b8" stroke-width="5.5" fill-opacity="0"/>
            </svg>
        """
        )
        assert drawing.contents[0].contents[0].fillColor == colors.Color(0, 0, 0, 0)

    def test_fillcolor_alpha_set_fillopacity(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<polygon fill="#ff000080"/>')
        poly = Polygon()
        converter.applyStyleOnShape(poly, node)
        assert poly.fillOpacity == 128 / 255
        assert poly.strokeOpacity == 1

    def test_strokecolor_alpha_set_strokeopacity(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<polygon stroke="#cccccca0"/>')
        poly = Polygon()
        converter.applyStyleOnShape(poly, node)
        assert poly.fillOpacity == 1
        assert poly.strokeOpacity == 160 / 255

    def test_opacity_applies_to_fill_and_stroke(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<polygon fill="red" stroke="blue" fill-opacity="0.5" opacity="0.4"/>'
        )
        poly = Polygon()
        converter.applyStyleOnShape(poly, node)
        assert poly.fillOpacity == pytest.approx(0.2)
        assert poly.fillColor.alpha == pytest.approx(0.2)
        assert poly.strokeOpacity == pytest.approx(0.4)

    def test_opacity_in_style_attribute(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<polygon fill="red" style="opacity: 50%"/>')
        poly = Polygon()
        converter.applyStyleOnShape(poly, node)
        assert poly.fillOpacity == pytest.approx(0.5)

    def test_opacity_composes_with_ancestors(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <g opacity="0.5">
                    <g>
                        <rect width="10" height="10" fill="red" opacity="0.5"/>
                    </g>
                    <rect width="10" height="10" fill="blue"/>
                </g>
                <rect width="10" height="10" fill="green"/>
            </svg>
        """
        )
        rects = []

        def collect(shape):
            if isinstance(shape, Rect):
                rects.append(shape)
            for child in getattr(shape, "contents", []):
                collect(child)

        collect(drawing)
        assert [r.fillColor.alpha for r in rects] == [0.25, 0.5, 1]

    def test_fillrule(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<polygon fill-rule="evenodd"/>')
        poly = Polygon()
        converter.applyStyleOnShape(poly, node)
        assert poly.fillMode == FILL_EVEN_ODD

    def test_dasharray(self):
        converter = svglib.Svg2RlgAttributeConverter()
        # normal
        assert converter.convertDashArray("5,3") == [5, 3]
        assert converter.convertDashArray("5 3") == [5, 3]
        # none / empty is a solid line, and must not raise
        assert converter.convertDashArray("none") == []
        assert converter.convertDashArray("") == []
        # per the spec: a negative value makes the whole list invalid,
        # and a list summing to zero is a solid line
        assert converter.convertDashArray("5,-3") == []
        assert converter.convertDashArray("0") == []
        assert converter.convertDashArray("0,0") == []
        # an odd number of values is repeated once
        assert converter.convertDashArray("1,2,3") == [1, 2, 3, 1, 2, 3]

    def test_dasharray_of_a_group_is_parsed_once(self, monkeypatch):
        """Each child of a group with a long dasharray used to parse it again."""
        calls = []
        parse = svglib.Svg2RlgAttributeConverter.convertLengthList

        def counting(self, svgAttr):
            calls.append(svgAttr)
            return parse(self, svgAttr)

        monkeypatch.setattr(
            svglib.Svg2RlgAttributeConverter, "convertLengthList", counting
        )
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            '<g stroke="red" stroke-dasharray="1 2 3">'
            + '<rect width="1" height="1"/>' * 50
            + "</g></svg>"
        )
        arrays = [
            shape.strokeDashArray
            for shape in drawing.contents[0].contents[0].contents
            if getattr(shape, "strokeDashArray", None)
        ]
        assert len(arrays) == 50
        assert arrays[0] == [1, 2, 3, 1, 2, 3]
        assert all(array is arrays[0] for array in arrays)
        assert len(calls) == 1

    def test_dasharray_in_rem_follows_the_root_font_size(self):
        converter = svglib.Svg2RlgAttributeConverter()
        converter.root_font_size = 10
        assert converter.convertDashArray("1rem,1rem") == [10, 10]
        converter.root_font_size = 20
        assert converter.convertDashArray("1rem,1rem") == [20, 20]

    def test_dasharray_none_applies_cleanly(self):
        # stroke-dasharray="none" used to raise ValueError (swallowed), leaving
        # the shape's default; it should simply set no dashing.
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<path d="M0,0 L9,0" stroke="black" stroke-dasharray="none"/>'
        )
        path = Path()
        converter.applyStyleOnShape(path, node)
        assert path.strokeDashArray == []

    @pytest.mark.parametrize(
        "attrs, expected",
        [
            ('stroke-dasharray="10 5" stroke-dashoffset="3"', [3, [10, 5]]),
            ('stroke-dasharray="10 5" stroke-dashoffset="3px"', [3, [10, 5]]),
            ('stroke-dasharray="10 5" style="stroke-dashoffset: 3"', [3, [10, 5]]),
            # the pattern repeats, and a negative offset moves it backwards
            ('stroke-dasharray="10 5" stroke-dashoffset="18"', [3, [10, 5]]),
            ('stroke-dasharray="10 5" stroke-dashoffset="-4"', [11, [10, 5]]),
            ('stroke-dasharray="80" stroke-dashoffset="80"', [80, [80, 80]]),
            # no offset, a whole number of patterns, an invalid one
            ('stroke-dasharray="10 5" stroke-dashoffset="0"', [10, 5]),
            ('stroke-dasharray="10 5" stroke-dashoffset="15"', [10, 5]),
            ('stroke-dasharray="10 5" stroke-dashoffset="abc"', [10, 5]),
            ('stroke-dasharray="10 5"', [10, 5]),
            # a solid line has nothing to offset
            ('stroke-dashoffset="3"', []),
            ('stroke-dasharray="none" stroke-dashoffset="3"', []),
        ],
    )
    def test_dashoffset(self, attrs, expected):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(f'<path d="M0,0 L9,0" stroke="black" {attrs}/>')
        path = Path()
        converter.applyStyleOnShape(path, node)
        assert path.strokeDashArray == expected

    def test_dashoffset_inherited(self):
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <g stroke="black" stroke-dasharray="10 5" stroke-dashoffset="3">
                    <path d="M0,10 L90,10"/>
                    <path d="M0,20 L90,20" stroke-dashoffset="4"/>
                </g>
            </svg>
        """
        )
        paths = []

        def collect(shape):
            if type(shape) is Path:  # not the NoStrokePath of the fill
                paths.append(shape)
            for child in getattr(shape, "contents", []):
                collect(child)

        collect(drawing)
        assert [p.strokeDashArray for p in paths] == [[3, [10, 5]], [4, [10, 5]]]

    def test_stroke(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<path d="m0,6.5h27m0,5H0" stroke="#FFF" stroke-opacity="0.5"/>'
        )
        path = Path()
        converter.applyStyleOnShape(path, node)
        assert path.strokeColor == colors.white
        assert path.strokeOpacity == 0.5
        assert path.strokeWidth == 1


class TestApplyTransformOnGroup:
    def test_translate_only_x(self):
        """
        When the second translate value is missing, 0 is assumed.
        """
        group = Group()
        converter = svglib.Svg2RlgShapeConverter(None)
        transform = "translate(10)"
        converter.applyTransformOnGroup(transform, group)
        assert group.transform == (1, 0, 0, 1, 10, 0)

    def test_transform_matrix(self):
        NEUTRAL_TRANSFORM = (1, 0, 0, 1, 0, 0)
        group = Group()
        converter = svglib.Svg2RlgShapeConverter(None)
        # if the values are not 6, ignore
        transform = "matrix(1 2 3 4 5)"
        converter.applyTransformOnGroup(transform, group)
        assert group.transform == NEUTRAL_TRANSFORM

        # Matrix-only
        group = Group()
        transform = "matrix(3 1 -1 3 30 40)"
        converter.applyTransformOnGroup(transform, group)
        assert group.transform == (3, 1, -1, 3, 30, 40)

        # Combination of matrix and translation
        group = Group()
        transform = "translate(40 40) matrix(3 1 -1 3 30 40)"
        converter.applyTransformOnGroup(transform, group)
        assert group.transform == (3, 1, -1, 3, 70, 80)


class TestStyleSheets:
    def test_css_stylesheet(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267" xml:space="preserve">
              <defs>
                <style type="text/css">
                path { fill:none; }
                #p1 { fill:rgb(255,0,0) !important; }
                #p2 { fill:rgb(255,0,0); }
                .paths { stroke-width:1.5; }
                </style>
              </defs>
              <g id="g1">
                <path id="p1" class="paths" d="M 0,-100 V 0 H 50"/>
                <path id="p2" class="paths other" style="fill: #000000"
                      d="M 0,100 V 0 H 50"/>
              </g>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        assert main_group.contents[0].contents[0].contents[0].fillColor == colors.red
        # The style on the element has precedence over the global style
        assert main_group.contents[0].contents[1].contents[0].fillColor == colors.black
        assert main_group.contents[0].contents[1].contents[0].strokeWidth == 1.5

    def test_css_stylesheet_multiple_style_tags(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267" xml:space="preserve">
              <defs>
                <style type="text/css">
                #p1 { fill:rgb(255,0,0) }
                </style>
                <style type="text/css">
                #p2 { fill:rgb(0,0,0); }
                </style>
              </defs>
              <g>
                <path id="p1" d="M 0,-100 V 0 H 50"/>
                <path id="p2" d="M 0,100 V 0 H 50"/>
              </g>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        assert main_group.contents[0].contents[0].contents[0].fillColor == colors.red
        assert main_group.contents[0].contents[1].contents[0].fillColor == colors.black

    def test_css_nth_of_type(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg viewBox="0 0 649 487">
              <style type="text/css">
.bold1:nth-of-type(2n) { font-weight: bold; font-size: 1.1em; }
</style>
              <g>
                <text class="bold1" x="324" y="304">A</text>
                <text class="bold1" x="324" y="384">B</text>
                <text class="bold1" x="324" y="464">C</text>
              </g>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        assert main_group.contents[0].contents[0].contents[0].fontName == "Helvetica"
        assert (
            main_group.contents[0].contents[1].contents[0].fontName == "Helvetica-Bold"
        )
        assert main_group.contents[0].contents[2].contents[0].fontName == "Helvetica"

    @staticmethod
    def _first_rect(item):
        if isinstance(item, Rect):
            return item
        for child in getattr(item, "contents", []):
            found = TestStyleSheets._first_rect(child)
            if found is not None:
                return found
        return None

    @pytest.mark.parametrize(
        "style, rect",
        [
            pytest.param("svg { fill: red }", "", id="svg"),
            pytest.param(":root { fill: red }", "", id="root"),
            pytest.param(
                ":root { --c: red } rect { fill: var(--c) }", "", id="root-property"
            ),
            pytest.param(
                "svg { --c: red }", 'style="fill: var(--c)"', id="svg-property"
            ),
        ],
    )
    @pytest.mark.parametrize("style_first", [True, False], ids=["before", "after"])
    def test_css_rule_for_the_root_element(self, style, rect, style_first):
        """A rule for the root <svg> applies to it, and what it sets is inherited."""
        style_tag = f"<style>{style}</style>"
        content = f'<rect width="10" height="10" {rect}/>'
        body = style_tag + content if style_first else content + style_tag
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            f"{body}</svg>"
        )
        assert self._first_rect(drawing).fillColor == colors.red

    def test_css_rule_for_the_root_element_sets_the_font_size(self):
        """The font size of the root <svg> is the one of the rule, for rem units."""
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
            "<style>svg { font-size: 50px }</style>"
            '<rect width="2rem" height="1rem"/></svg>'
        )
        rect = self._first_rect(drawing)
        assert (rect.width, rect.height) == (100, 50)

    def test_import_rule_no_crash(self):
        # Just test that svglib does not crash. Import rules are currently ignored.
        drawing = drawing_from_svg(
            """
            <svg>
              <defs>
                <style type="text/css">
                  @import url('https://fonts.example.org/css2?family=Ubuntu+Condensed');
                </style>
              </defs>
            </svg>
        """
        )
        assert drawing is not None

    @pytest.mark.parametrize(
        "bad_rule",
        [
            "svg|rect { fill: blue }",
            "rect:unknown(1) { fill: blue }",
            "rect > { fill: blue }",
            "{ fill: blue }",
        ],
    )
    def test_invalid_css_rule_is_skipped(self, bad_rule):
        """A rule that cannot be parsed is skipped, and the others still apply."""
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" width="50" height="50">
              <style>
                {bad_rule}
                circle {{ fill: red }}
              </style>
              <circle cx="10" cy="10" r="5"/>
            </svg>
        """
        )
        circle = drawing.contents[0].contents[0]
        assert circle.fillColor.hexval() == "0xff0000"


@pytest.mark.parametrize(
    "value, expected",
    [
        ("rgb(255 0 0)", (1, 0, 0, 1)),
        ("rgb(100% 0% 0%)", (1, 0, 0, 1)),
        ("rgb(255 0 0 / 50%)", (1, 0, 0, 0.5)),
        ("rgba(255 0 0 / 0.25)", (1, 0, 0, 0.25)),
        ("RGB( 255  0  0 / 2 )", (1, 0, 0, 1)),
        ("rgb(255, 0, 0, 0.5)", (1, 0, 0, 0.5)),
        ("rgba(255, 0, 0, 50%)", (1, 0, 0, 0.5)),
        ("rgba(255, 0, 0)", (1, 0, 0, 1)),
        ("hsl(120 100% 25%)", (0, 0.5, 0, 1)),
        ("hsl(0.5turn 100% 50% / 50%)", (0, 1, 1, 0.5)),
        ("hsla(120, 100%, 25%, 50%)", (0, 0.5, 0, 0.5)),
    ],
)
def test_rgb_and_hsl_in_the_css_color_4_syntax(value, expected):
    color = svglib.Svg2RlgAttributeConverter().convertColor(value)
    assert (color.red, color.green, color.blue, color.alpha) == pytest.approx(
        expected, abs=0.005
    )


def _drawing_of(svg):
    return svglib.svg2rlg(
        io.BytesIO(
            (
                f'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9">{svg}'
                "</svg>"
            ).encode()
        )
    )


def _leaf_shapes(node):
    for item in node.contents:
        if hasattr(item, "contents"):
            yield from _leaf_shapes(item)
        else:
            yield item


RECT = '<rect width="5" height="5"'


@pytest.mark.parametrize(
    "svg",
    [
        # inside a style attribute
        f'{RECT} style="fill: red !important; fill: blue"/>',
        f'{RECT} style="fill: blue; fill: red !important"/>',
        f'{RECT} style="fill: red ! important; fill: blue"/>',
        f'{RECT} style="fill: red !IMPORTANT; fill: blue"/>',
        # inside a rule
        f"<style>rect {{ fill: red !important; fill: blue }}</style>{RECT}/>",
        # a style sheet wins over the style attribute, and over a later rule
        (f'<style>rect {{ fill: red !important }}</style>{RECT} style="fill: blue"/>'),
        f"<style>rect {{ fill: red !important }} rect {{ fill: blue }}</style>{RECT}/>",
        (
            "<style>#a { fill: blue } rect { fill: red !important }</style>"
            f'{RECT} id="a"/>'
        ),
        # the style attribute wins over a style sheet if it is important
        (f'<style>rect {{ fill: blue }}</style>{RECT} style="fill: red !important"/>'),
        (
            "<style>rect { fill: blue !important }</style>"
            f'{RECT} style="fill: red !important"/>'
        ),
    ],
)
def test_important_declaration_wins(svg):
    shape = next(_leaf_shapes(_drawing_of(svg)))
    assert shape.fillColor.hexval() == "0xff0000"


def test_important_display_of_a_style_sheet_wins_over_the_style_attribute():
    svg = (
        "<style>rect { display: none !important }</style>"
        f'{RECT} style="display: inline"/><circle r="2" fill="lime"/>'
    )
    shapes = list(_leaf_shapes(_drawing_of(svg)))
    assert [type(shape).__name__ for shape in shapes] == ["Circle"]


@pytest.mark.parametrize(
    "svg",
    [
        '<rect width="5" height="5" style="FILL: red"/>',
        '<style>rect { Fill: red }</style><rect width="5" height="5"/>',
        '<rect width="5" height="5" style="fill: blue; FILL: red"/>',
        '<g style="--Main: red">'
        + '<rect width="5" height="5" style="FILL: var(--Main)"/></g>',
        f'{RECT} style="FILL: red !important; fill: blue"/>',
        f'<style>rect {{ Fill: red !IMPORTANT }}</style>{RECT} style="fill: blue"/>',
    ],
)
def test_css_property_names_in_any_case(svg):
    shape = next(_leaf_shapes(_drawing_of(svg)))
    assert shape.fillColor.hexval() == "0xff0000"


@pytest.mark.parametrize(
    "svg",
    [
        '<rect x="1 2" y="1,2,3" width="5" height="5"/>',
        '<rect width="1 2" height="5"/>',
        '<rect width="5" height="5" rx="1 2" ry="1,2"/>',
        '<circle cx="1 2" cy="1 2" r="5"/>',
        '<circle r="1 2"/>',
        '<ellipse cx="1 2" cy="1 2" rx="1 2" ry="1 2"/>',
        '<line x1="1 2" y1="1 2" x2="3 4" y2="3 4" stroke="red"/>',
        '<svg x="1 2" y="1 2" width="1 2" height="1 2"><rect width="3" height="3"/>'
        "</svg>",
    ],
)
def test_list_in_an_attribute_of_one_length_is_ignored(svg):
    # Several numbers in x, width, r and so on are invalid, so the value is ignored
    # as in browsers, and the conversion does not fail
    assert _drawing_of(svg) is not None


def test_list_in_an_attribute_of_one_length_is_as_if_missing():
    rect = next(_leaf_shapes(_drawing_of('<rect x="1 2" width="5" height="5"/>')))
    assert (rect.x, rect.width, rect.height) == (0, 5, 5)
    rect = next(_leaf_shapes(_drawing_of('<rect width="1 2" height="5"/>')))
    assert rect.width == 0


def test_list_in_the_position_of_a_text_is_kept():
    text = next(_leaf_shapes(_drawing_of('<text x="1 2 3" y="5">abc</text>')))
    assert text.x == 1


@pytest.mark.parametrize(
    "svg",
    [
        '<rect width="nan" height="5"/>',
        '<rect width="1e999" height="5"/>',
        '<line x1="0" y1="0" x2="5" y2="5" stroke="red" stroke-width="nan"/>',
        '<polyline points="1e999,nan" stroke="red"/>',
        '<polygon points="0,0 1e999,1 nan,2" stroke="red"/>',
        '<text x="1" y="1" font-size="nan">abc</text>',
        '<text x="1" y="1" font-size="1e999">abc</text>',
        '<text x="1" y="1" font-size="12 14">abc</text>',
        '<path id="p" d="M0 0 L5 0"/>'
        + '<text><textPath href="#p" startOffset="nan">abc</textPath></text>',
        '<line x1="0" y1="0" x2="5" y2="5" stroke="red" stroke-dasharray="1 1"'
        + ' stroke-dashoffset="1 2"/>',
        '<linearGradient id="g"><stop offset="nan" stop-color="red"/></linearGradient>'
        + '<rect width="5" height="5" fill="url(#g)"/>',
    ],
)
def test_non_finite_number_does_not_break_the_rendering(svg):
    # nan, inf and 1e999 are invalid, as in browsers: the value is ignored and
    # the drawing still renders, instead of failing with ValueError or OverflowError
    drawing = _drawing_of(svg)
    renderPDF.drawToFile(drawing, io.BytesIO())


def test_non_finite_width_is_as_if_missing():
    rect = next(_leaf_shapes(_drawing_of('<rect width="nan" height="5"/>')))
    assert (rect.width, rect.height) == (0, 5)


def test_non_finite_stroke_width_is_as_if_missing():
    line = next(
        _leaf_shapes(
            _drawing_of('<line x2="5" y2="5" stroke="red" stroke-width="nan"/>')
        )
    )
    assert line.strokeWidth == 1


def test_non_finite_points_are_ignored(caplog):
    with caplog.at_level(logging.WARNING):
        shapes = list(
            _leaf_shapes(_drawing_of('<polyline points="1e999,nan" stroke="red"/>'))
        )
    assert shapes == []
    assert "Ignoring the points of '1e999' after an invalid value" in caplog.text


@pytest.mark.parametrize(
    "attribute",
    [
        'font-size="nan"',
        'font-size="1e999"',
        'font-size="12 14"',
    ],
)
def test_invalid_font_size_is_as_if_missing(attribute, caplog):
    with caplog.at_level(logging.WARNING):
        invalid = next(
            _leaf_shapes(_drawing_of(f'<text x="1" y="5" {attribute}>abc</text>'))
        )
        missing = next(_leaf_shapes(_drawing_of('<text x="1" y="5">abc</text>')))
    assert (invalid.fontSize, invalid.y) == (missing.fontSize, missing.y)
    assert "Ignoring invalid" in caplog.text


def test_non_finite_text_path_offset_is_as_if_zero(caplog):
    def strings(svg):
        return [s for s in _leaf_shapes(_drawing_of(svg)) if isinstance(s, String)]

    with caplog.at_level(logging.WARNING):
        invalid = strings(
            '<path id="p" d="M0 0 L5 0"/><text>'
            '<textPath href="#p" startOffset="nan">abc</textPath></text>'
        )
        zero = strings(
            '<path id="p" d="M0 0 L5 0"/><text>'
            '<textPath href="#p" startOffset="0">abc</textPath></text>'
        )
    assert [s.x for s in invalid] == [s.x for s in zero]
    assert "Ignoring invalid startOffset='nan'" in caplog.text


@pytest.mark.parametrize("dasharray", ["1 1", "4 2"])
def test_list_in_a_dash_offset_is_ignored(dasharray, caplog):
    with caplog.at_level(logging.WARNING):
        line = next(
            _leaf_shapes(
                _drawing_of(
                    f'<line x2="5" y2="5" stroke="red" stroke-dasharray="{dasharray}"'
                    ' stroke-dashoffset="1 2"/>'
                )
            )
        )
    assert line.strokeDashArray == [float(v) for v in dasharray.split()]
    assert "Ignoring invalid stroke-dashoffset='1 2'" in caplog.text


@pytest.mark.parametrize(
    "method, value, expected",
    [
        ("convertLineCap", "Round", 1),
        ("convertLineCap", " SQUARE ", 2),
        ("convertLineJoin", "ROUND", 1),
        ("convertLineJoin", "Bevel", 2),
        ("convertFillRule", "EVENODD", FILL_EVEN_ODD),
        ("convertFillRule", "foo", FILL_NON_ZERO),
    ],
)
def test_keywords_in_any_case(method, value, expected):
    assert getattr(svglib.Svg2RlgAttributeConverter(), method)(value) == expected


@pytest.mark.parametrize(
    "radii, expected",
    [
        ('rx="2" ry="auto"', (2, 2)),
        ('rx="AUTO" ry="3"', (3, 3)),
        ('rx="auto" ry="auto"', (0, 0)),
        ('rx="2" ry="3"', (2, 3)),
    ],
)
def test_auto_radius_of_an_ellipse(radii, expected):
    drawing = svglib.svg2rlg(
        io.BytesIO(
            (
                '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9">'
                f'<ellipse cx="4" cy="4" {radii}/></svg>'
            ).encode()
        )
    )
    ellipse = drawing.contents[0].contents[0]
    assert (ellipse.rx, ellipse.ry) == expected


@pytest.mark.parametrize(
    "svg, fill, stroke",
    [
        ('<rect width="5" height="5" fill="foo"/>', (0, 0, 0), None),
        ('<rect width="5" height="5" style="fill:foo"/>', (0, 0, 0), None),
        ('<g fill="red"><rect width="5" height="5" fill="foo"/></g>', (1, 0, 0), None),
        (
            '<g fill="red"><g fill="bar"><rect width="5" height="5" fill="x"/></g></g>',
            (1, 0, 0),
            None,
        ),
        (
            '<g stroke="blue"><rect width="5" height="5" stroke="foo"/></g>',
            (0, 0, 0),
            (0, 0, 1),
        ),
        ('<rect width="5" height="5" fill="none"/>', None, None),
    ],
)
def test_invalid_paint_is_ignored_like_a_missing_one(svg, fill, stroke):
    drawing = svglib.svg2rlg(
        io.BytesIO(
            (
                '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9">'
                f"{svg}</svg>"
            ).encode()
        )
    )
    shape = drawing.contents[0]
    while hasattr(shape, "contents"):
        shape = shape.contents[-1]

    def rgb(color):
        return None if color is None else (color.red, color.green, color.blue)

    assert rgb(shape.fillColor) == fill
    assert rgb(shape.strokeColor) == stroke


@pytest.mark.parametrize(
    "radii, expected",
    [
        ('rx="100"', (40, 20)),
        ('ry="100"', (40, 20)),
        ('rx="100" ry="5"', (40, 5)),
        ('rx="5" ry="100"', (5, 20)),
        ('rx="10"', (10, 10)),
        ('rx="30"', (30, 20)),
    ],
)
def test_rect_radii_are_limited_after_the_missing_one_is_copied(radii, expected):
    drawing = svglib.svg2rlg(
        io.BytesIO(
            (
                '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
                f'<rect width="80" height="40" {radii}/></svg>'
            ).encode()
        )
    )
    rect = drawing.contents[0].contents[0]
    assert rect_radii(rect) == expected


class TestTransformOrigin:
    """The transform of an element is applied around its transform-origin."""

    @staticmethod
    def bounds(attrs):
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"'
            ' viewBox="0 0 100 100"><rect x="10" y="20" width="40" height="10"'
            f' fill="red" transform="rotate(40)" {attrs}/></svg>'
        )
        return drawing.getBounds()

    @pytest.mark.parametrize(
        ("origin", "x", "y"),
        [
            ("10 20", 10, 20),
            ("10px 20px", 10, 20),
            ("10,20", 10, 20),
            ("10 20 5", 10, 20),
            ("left top", 0, 0),
            ("top left", 0, 0),
            ("center", 50, 50),
            ("right bottom", 100, 100),
            ("bottom right", 100, 100),
            ("50% 25%", 50, 25),
            ("25%", 25, 50),
            ("top", 50, 0),
            ("bottom", 50, 100),
            ("left", 0, 50),
            ("-10 -20", -10, -20),
            ("CENTER", 50, 50),
        ],
    )
    def test_transform_origin(self, origin, x, y):
        around = f'transform="rotate(40)" transform-origin="{origin}"'
        explicit = f'transform="translate({x} {y}) rotate(40) translate({-x} {-y})"'
        expected = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"'
            ' viewBox="0 0 100 100"><rect x="10" y="20" width="40" height="10"'
            f' fill="red" {explicit}/></svg>'
        ).getBounds()
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"'
            ' viewBox="0 0 100 100"><rect x="10" y="20" width="40" height="10"'
            f' fill="red" {around}/></svg>'
        )
        assert drawing.getBounds() == pytest.approx(expected)

    @pytest.mark.parametrize(
        "attrs",
        [
            'transform-origin="foo"',
            'transform-origin="1 2 3 4"',
            'transform-origin="left right"',
            'transform-origin="top bottom"',
            'transform-origin="1 2px 3 4"',
            'transform-origin=""',
            'transform-origin="10 20" transform-box="fill-box"',
            'transform-origin="10 20" transform-box="stroke-box"',
        ],
    )
    def test_invalid_origin_or_other_box_is_ignored(self, attrs):
        # the rect of bounds() has transform="rotate(40)" already
        assert self.bounds(attrs) == pytest.approx(self.bounds(""))

    def test_origin_changes_the_result(self):
        assert self.bounds('transform-origin="50 50"') != pytest.approx(self.bounds(""))

    def test_transform_origin_of_a_group_and_of_use(self):
        shape = '<rect x="10" y="20" width="40" height="10" fill="red"/>'
        explicit = (
            f'<g transform="translate(50 50) rotate(40) translate(-50 -50)">{shape}</g>'
        )
        around = f'<g transform="rotate(40)" transform-origin="50 50">{shape}</g>'
        used = (
            f'<defs><g id="s">{shape}</g></defs>'
            '<use href="#s" transform="rotate(40)" transform-origin="50 50"/>'
        )

        def drawing(body):
            return drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"'
                f' viewBox="0 0 100 100">{body}</svg>'
            ).getBounds()

        assert drawing(around) == pytest.approx(drawing(explicit))
        assert drawing(used) == pytest.approx(drawing(explicit))
