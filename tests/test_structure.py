"""Document structure: groups, switch, symbol and view boxes."""

import pytest
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import (
    Group,
    Path,
    Rect,
)

from svglib import svglib
from tests.utils import (
    drawing_from_svg,
)


class TestGroupNode:
    def test_svg_groups_have_svgid(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267">
                <g id="g856">
                    <rect
                         y="107.07929"
                         x="64.942139"
                         height="19.506001"
                         width="34.690311"
                         id="rect850"
                </g>
            </svg>
        """
        )
        main_group = drawing.contents[0]

        (gr,) = main_group.contents
        assert gr.svgid == "g856"
        assert isinstance(gr, Group)

    def test_created_groups_have_svgid_of_their_content(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267">
                <g id="g856">
                    <rect
                         y="107.07929"
                         x="64.942139"
                         height="19.506001"
                         width="34.690311"
                         id="rect850"
                    <rect
                         y="136.5135"
                         x="108.62624"
                         height="17.637161"
                         width="29.083796"
                         id="rect852"
                    <path
                       d="M 601.06712,388.63166 H 954.67961"
                       id="path819" />
                </g>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        (gr,) = main_group.contents

        r1_gr, r2_gr, pth_gr = gr.contents
        assert r1_gr.svgid == "rect850"
        assert r2_gr.svgid == "rect852"
        assert pth_gr.svgid == "path819"
        assert isinstance(pth_gr, Group)

    def test_display_none_in_style_attribute(self):
        """display:none set through the style attribute hides the node."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="100" height="100">
                <rect x="5" y="5" width="10" height="10"/>
                <rect x="5" y="25" width="10" height="10" style="display:none"/>
                <g style="display:none">
                    <rect x="5" y="45" width="10" height="10"/>
                </g>
            </svg>
        """
        )
        rects = []

        def collect(node):
            for child in getattr(node, "contents", []):
                if isinstance(child, Rect):
                    rects.append(child)
                collect(child)

        collect(drawing)
        assert [rect.y for rect in rects] == [5]

    def test_visibility_hidden(self):
        """visibility hidden/collapse hides the node, and is inheritable."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="100" height="100">
                <rect x="5" y="5" width="10" height="10"/>
                <rect x="5" y="25" width="10" height="10" visibility="hidden"/>
                <rect x="5" y="45" width="10" height="10" style="visibility:collapse"/>
                <g visibility="hidden">
                    <rect x="5" y="65" width="10" height="10"/>
                    <rect x="5" y="85" width="10" height="10" visibility="visible"/>
                </g>
            </svg>
        """
        )
        rects = []

        def collect(node):
            for child in getattr(node, "contents", []):
                if isinstance(child, Rect):
                    rects.append(child)
                collect(child)

        collect(drawing)
        assert [rect.y for rect in rects] == [5, 85]

    def test_svg_layers_have_label(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg width="777" height="267">
                <g inkscape:groupmode="layer"
                 id="layer2"
                 inkscape:label="x_axis"
                 style="display:inline"
                 transform="translate(-476.20282,35.510971)">
                <path
                   d="M 601.06712,388.63166 H 954.67961"
                   id="path819" />
                </g>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        (gr,) = main_group.contents
        assert gr.label == "x_axis"


class TestUseOfSymbolViewBox:
    VIEWPORT = 'x="10" y="10" width="100" height="50"'

    @pytest.mark.parametrize(
        "symbol, use, bounds",
        [
            # meet, centered: the circle is 50 x 50 in the viewport 100 x 50 (pt)
            ('viewBox="0 0 10 10"', VIEWPORT, (26.25, 105, 63.75, 142.5)),
            (
                'viewBox="0 0 10 10" preserveAspectRatio="xMinYMin meet"',
                VIEWPORT,
                (7.5, 105, 45, 142.5),
            ),
            (
                'viewBox="0 0 10 10" preserveAspectRatio="xMaxYMax meet"',
                VIEWPORT,
                (45, 105, 82.5, 142.5),
            ),
            # the whole viewport
            (
                'viewBox="0 0 10 10" preserveAspectRatio="none"',
                VIEWPORT,
                (7.5, 105, 82.5, 142.5),
            ),
            # slice: the circle is 100 x 100, centered in the viewport
            (
                'viewBox="0 0 10 10" preserveAspectRatio="xMidYMid slice"',
                VIEWPORT,
                (7.5, 86.25, 82.5, 161.25),
            ),
            # the corner of the viewBox is the corner of the viewport
            (
                'viewBox="10 10 10 10"',
                'x="10" y="10" width="100" height="100"',
                (7.5, 67.5, 82.5, 142.5),
            ),
            # width and height are 100% of the viewport by default
            ('viewBox="0 0 10 10"', 'x="0" y="0"', (0, 0, 150, 150)),
        ],
    )
    def test_use_of_symbol_with_view_box(self, symbol, use, bounds):
        """The viewBox of a <symbol> was ignored: it was drawn at its own size."""
        # the circle fills the viewBox, whatever its corner
        center = 15 if 'viewBox="10 10' in symbol else 5
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"
                 viewBox="0 0 200 200">
                <defs>
                    <symbol id="s" {symbol}>
                        <circle cx="{center}" cy="{center}" r="5"/>
                    </symbol>
                </defs>
                <use href="#s" {use}/>
            </svg>
        """
        )
        assert drawing.getBounds() == pytest.approx(bounds)

    def test_use_of_symbol_without_view_box(self):
        """A <symbol> without a viewBox is drawn at its own size."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"
                 viewBox="0 0 200 200">
                <defs><symbol id="s"><circle cx="5" cy="5" r="5"/></symbol></defs>
                <use href="#s" x="10" y="10" width="100" height="50"/>
            </svg>
        """
        )
        assert drawing.getBounds() == pytest.approx((7.5, 135, 15, 142.5))


class TestSwitchNode:
    @pytest.mark.parametrize(
        "condition", ['requiredExtensions=""', 'systemLanguage=""']
    )
    @pytest.mark.parametrize("language", ["en_US", ""])
    def test_empty_condition_is_false(self, condition, language, monkeypatch):
        # an empty language is what svglib gets when the system language is unknown
        monkeypatch.setattr(svglib, "_default_language", lambda: language)
        drawing = drawing_from_svg(
            f"""<svg width="100" height="100"><switch>
              <rect {condition} width="20" height="20"/>
              <rect width="40" height="40"/>
            </switch></svg>"""
        )
        switch_group = drawing.contents[0].contents[0]
        rect = switch_group.contents[0]
        assert (rect.width, rect.height) == (40, 40)

    @staticmethod
    def _find_rects(shape):
        from reportlab.graphics.shapes import Rect

        results = []
        if isinstance(shape, Rect):
            results.append(shape)
        if hasattr(shape, "contents"):
            for item in shape.contents:
                results.extend(TestSwitchNode._find_rects(item))
        return results

    def test_switch_skips_unsupported_extension(self):
        """<switch> skips children with requiredExtensions and renders the fallback."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <switch>
                    <rect requiredExtensions="http://ns.adobe.com/AdobeIllustrator/10.0/"
                          width="100" height="100" fill="red"/>
                    <rect width="50" height="50" fill="blue"/>
                </switch>
            </svg>
        """
        )
        rects = self._find_rects(drawing)
        assert len(rects) == 1
        assert rects[0].fillColor.hexval() == "0x0000ff"

    def test_switch_skips_unsupported_feature(self):
        """<switch> must skip children with unsupported requiredFeatures."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <switch>
                    <rect requiredFeatures="http://www.w3.org/TR/SVG11/feature#Animation"
                          width="100" height="100" fill="red"/>
                    <rect width="50" height="50" fill="green"/>
                </switch>
            </svg>
        """
        )
        rects = self._find_rects(drawing)
        assert len(rects) == 1
        assert rects[0].fillColor.hexval() == "0x008000"

    def test_switch_renders_supported_feature(self):
        """<switch> renders the first child whose requiredFeatures are all supported."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <switch>
                    <rect requiredFeatures="http://www.w3.org/TR/SVG11/feature#Shape"
                          width="100" height="100" fill="blue"/>
                    <rect width="50" height="50" fill="red"/>
                </switch>
            </svg>
        """
        )
        rects = self._find_rects(drawing)
        assert len(rects) == 1
        assert rects[0].fillColor.hexval() == "0x0000ff"

    def test_switch_matches_system_language(self, monkeypatch):
        """<switch> renders the first child whose systemLanguage matches the locale."""
        for var in ("LC_ALL", "LC_CTYPE", "LANGUAGE"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("LANG", "de_DE.UTF-8")
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <switch>
                    <rect systemLanguage="fr" width="100" height="100" fill="red"/>
                    <rect systemLanguage="de" width="80" height="80" fill="green"/>
                    <rect width="50" height="50" fill="blue"/>
                </switch>
            </svg>
        """
        )
        rects = self._find_rects(drawing)
        assert len(rects) == 1
        assert rects[0].fillColor.hexval() == "0x008000"  # "de" matches "de_DE"

    def test_switch_skips_nonmatching_system_language(self, monkeypatch):
        """<switch> skips a non-matching systemLanguage and renders the fallback."""
        for var in ("LC_ALL", "LC_CTYPE", "LANGUAGE"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("LANG", "en_US.UTF-8")
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <switch>
                    <rect systemLanguage="fr" width="100" height="100" fill="red"/>
                    <rect width="50" height="50" fill="blue"/>
                </switch>
            </svg>
        """
        )
        rects = self._find_rects(drawing)
        assert len(rects) == 1
        assert rects[0].fillColor.hexval() == "0x0000ff"  # "fr" skipped, fallback used


class TestSymbolNode:
    def test_symbol_unused(self):
        """<symbol> by itself should not be rendered."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="900" height="600" viewBox="0 0 100 100">
                <symbol id="X">
                    <path d="M 0,0100 V 0 H 50"/>
                </symbol>
            </svg>
        """
        )
        assert drawing.contents[0].contents == []

    def test_symbol_node(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="900" height="600" viewBox="0 0 100 100">
                <defs>
                    <symbol id="X">
                        <path d="M 0,-100 V 0 H 50"/>
                    </symbol>
                </defs>
                <use xlink:href="#X" fill="#f00"/>
            </svg>
        """
        )
        use_group = drawing.contents[0].contents[0].contents[0]
        assert isinstance(use_group.contents[0].contents[0], svglib.NoStrokePath)
        assert isinstance(use_group.contents[0].contents[1], Path)


class TestViewBox:
    def test_nonzero_origin(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="1200" height="800"
                 viewBox="-60 -40 120 80">
                <g fill="#E70013">
                    <rect x="-60" y="-40" width="120" height="80"/>
                </g>
            </svg>
        """
        )
        # Main group coordinates are translated to match the viewBox origin
        assert drawing.contents[0].transform == (7.5, 0.0, 0.0, -7.5, 450.0, 300.0)

    def test_percent_width_height(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="100%" height="100%"
                 viewBox="0 0 480 360">
                <g fill="#E70013">
                    <rect x="60" y="40" width="120" height="80"/>
                </g>
            </svg>
        """
        )
        assert (drawing.width, drawing.height) == (360.0, 270.0)

    def test_no_width_height(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 viewBox="0 0 480 360">
                <g fill="#E70013">
                    <rect x="60" y="40" width="120" height="80"/>
                </g>
            </svg>
        """
        )
        assert (drawing.width, drawing.height) == (360.0, 270.0)

    def test_preserve_aspect_ratio_meet_default(self):
        """Mismatched aspect ratios use uniform (min) scale by default."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="12cm" height="5.25cm" viewBox="0 0 1200 400">
                <rect width="100" height="100"/>
            </svg>
        """
        )
        t = drawing.contents[0].transform
        x_scale = t[0]
        y_scale = abs(t[3])
        assert pytest.approx(x_scale) == y_scale

    def test_preserve_aspect_ratio_none(self):
        """preserveAspectRatio="none" uses independent x/y scales."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="12cm" height="5.25cm" viewBox="0 0 1200 400"
                 preserveAspectRatio="none">
                <rect width="100" height="100"/>
            </svg>
        """
        )
        t = drawing.contents[0].transform
        x_scale = t[0]
        y_scale = abs(t[3])
        assert x_scale != pytest.approx(y_scale)

    def test_preserve_aspect_ratio_slice(self):
        """preserveAspectRatio="xMidYMid slice" uses uniform (max) scale."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="12cm" height="5.25cm" viewBox="0 0 1200 400"
                 preserveAspectRatio="xMidYMid slice">
                <rect width="100" height="100"/>
            </svg>
        """
        )
        t = drawing.contents[0].transform
        x_scale = t[0]
        y_scale = abs(t[3])
        # slice uses max scale, so the larger scale (y_scale ~0.372) should be used
        assert pytest.approx(x_scale) == y_scale
        # The uniform scale should be the larger one (max of the two raw scales, ~0.372)
        assert x_scale > 0.284

    @pytest.mark.parametrize(
        "align, size, bounds",
        [
            # The circle of a viewBox 10 x 10 in a viewport narrower than high, as
            # in browsers: yMin is at the top, yMax at the bottom (bounds in pt)
            ("xMidYMin meet", (80, 180), (7.5, 82.5, 67.5, 142.5)),
            ("xMidYMid meet", (80, 180), (7.5, 45, 67.5, 105)),
            ("xMidYMax meet", (80, 180), (7.5, 7.5, 67.5, 67.5)),
            # and xMin at the left, xMax at the right, as before
            ("xMinYMid meet", (180, 80), (7.5, 82.5, 67.5, 142.5)),
            ("xMaxYMid meet", (180, 80), (82.5, 82.5, 142.5, 142.5)),
        ],
    )
    def test_nested_svg_preserve_aspect_ratio_alignment(self, align, size, bounds):
        """The yMin and yMax of a nested <svg> were the other way round."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"
                 viewBox="0 0 200 200">
                <svg x="10" y="10" width="{size[0]}" height="{size[1]}"
                     viewBox="0 0 10 10" preserveAspectRatio="{align}">
                    <circle cx="5" cy="5" r="5"/>
                </svg>
            </svg>
        """
        )
        assert drawing.getBounds() == pytest.approx(bounds)

    @pytest.mark.parametrize(
        "view_box, center, bounds",
        [
            # the corner of the viewBox is the corner of the viewport: the circle
            # of 5 at the center of the viewBox 30 x 30 is at the center of the
            # viewport 100 x 50 (bounds in pt)
            ("10 10 30 30", (25, 25), (38.75, 117.5, 51.25, 130)),
            ("0 0 30 30", (15, 15), (38.75, 117.5, 51.25, 130)),
            ("-10 5 30 30", (5, 20), (38.75, 117.5, 51.25, 130)),
        ],
    )
    def test_nested_svg_view_box_origin(self, view_box, center, bounds):
        """The x and y of the viewBox of a nested <svg> were ignored."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"
                 viewBox="0 0 200 200">
                <svg x="10" y="10" width="100" height="50" viewBox="{view_box}">
                    <circle cx="{center[0]}" cy="{center[1]}" r="5"/>
                </svg>
            </svg>
        """
        )
        assert drawing.getBounds() == pytest.approx(bounds)

    def test_preserve_aspect_ratio_matched_aspect_ratio(self):
        """When aspect ratios match exactly, scale is unchanged."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="1200" height="800" viewBox="-60 -40 120 80">
                <rect width="10" height="10"/>
            </svg>
        """
        )
        t = drawing.contents[0].transform
        x_scale = t[0]
        y_scale = abs(t[3])
        assert pytest.approx(x_scale) == y_scale

    @staticmethod
    def find_clipping(item):
        if isinstance(item, svglib.ClippingPath):
            return item
        for child in getattr(item, "contents", []):
            if (found := TestViewBox.find_clipping(child)) is not None:
                return found
        return None

    @pytest.mark.parametrize(
        "attributes, content, clipped",
        [
            # content larger than the viewport is clipped to it
            ('width="100" height="50"', '<rect width="150" height="80"/>', True),
            (
                'width="100" height="50" viewBox="0 0 50 50" '
                'preserveAspectRatio="xMidYMid slice"',
                '<rect width="50" height="50"/>',
                True,
            ),
            (
                'width="100" height="50" style="overflow: hidden"',
                '<rect width="150" height="80"/>',
                True,
            ),
            # content in the viewport, or overflow that is visible or auto, is not
            ('width="100" height="50"', '<rect width="90" height="40"/>', False),
            (
                'width="100" height="50" overflow="visible"',
                '<rect width="150" height="80"/>',
                False,
            ),
            (
                'width="100" height="50" style="overflow: auto"',
                '<rect width="150" height="80"/>',
                False,
            ),
        ],
    )
    def test_nested_svg_clips_overflow_to_viewport(self, attributes, content, clipped):
        """The content of a nested <svg> outside of its viewport was drawn."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"
                 viewBox="0 0 200 200">
                <svg x="20" y="10" {attributes}>{content}</svg>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert (clipping is not None) is clipped
        if clipped:
            # the viewport, in the units of the parent
            assert clipping.getBounds() == pytest.approx((20, 10, 120, 60))

    @pytest.mark.parametrize(
        "attributes, size",
        [
            ("", (200, 100)),
            ('width="50"', (50, 100)),
            ('height="50"', (200, 50)),
        ],
    )
    def test_nested_svg_without_size_fills_parent_viewport(self, attributes, size):
        """The percentages in a nested <svg> without width or height were 0."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
                <svg {attributes}><rect width="100%" height="100%"/></svg>
            </svg>
        """
        )
        x0, y0, x1, y1 = drawing.contents[0].getBounds()
        assert (x1 - x0, y1 - y0) == pytest.approx((size[0] * 0.75, size[1] * 0.75))

    @pytest.mark.parametrize(
        "content",
        [
            '<svg width="50" height="50" viewBox="0 0 0 10">{rect}</svg>',
            '<svg width="50" height="50" viewBox="0 0 10 0">{rect}</svg>',
            '<symbol id="s" viewBox="0 0 0 10">{rect}</symbol>'
            '<use href="#s" width="50" height="50"/>',
        ],
    )
    def test_view_box_without_area_is_not_rendered(self, content):
        """The content of a viewBox with no width or height was drawn."""
        content = content.format(rect='<rect width="20" height="20"/>')
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                {content}<circle cx="80" cy="80" r="10"/>
            </svg>
        """
        )
        # only the circle is left
        bounds = drawing.contents[0].getBounds()
        assert bounds == pytest.approx((52.5, 7.5, 67.5, 22.5))

    def test_view_box_with_negative_size_is_ignored(self):
        """A negative size made the viewBox mirror its content away."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <svg width="50" height="50" viewBox="0 0 -10 10">
                    <rect width="20" height="20"/>
                </svg>
            </svg>
        """
        )
        assert drawing.contents[0].getBounds() == pytest.approx((0, 60, 15, 75))


def test_malformed_viewbox_is_ignored():
    # A viewBox that is not four numbers used to raise TypeError from
    # Box(*values); per the SVG spec an invalid viewBox is ignored, falling
    # back to width/height, instead of crashing.
    for view_box in ("0 0 100", "0 0 100 100 200", "0 0 abc 100", "0,0,100"):
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="50" height="40" '
            'viewBox="%s"><rect x="1" y="1" width="5" height="5"/></svg>' % view_box
        )
        assert drawing is not None


@pytest.mark.parametrize("transform", ["scale(0)", "scale(1,0)", "matrix(1 1 1 1 0 0)"])
@pytest.mark.parametrize(
    "content",
    [
        '<rect width="10" height="10" transform="{}"/>',
        '<g transform="{}"><rect width="10" height="10"/></g>',
        '<text x="1" y="9" transform="{}">a</text>',
    ],
    ids=["shape", "group", "text"],
)
def test_non_invertible_transform_is_not_rendered(content, transform):
    drawing = drawing_from_svg(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        + content.format(transform)
        + '<rect x="20" y="20" width="10" height="10"/></svg>'
    )
    # only the second rect is drawn
    assert drawing.getBounds() == pytest.approx((15, 52.5, 22.5, 60))
    assert renderPDF.drawToString(drawing).startswith(b"%PDF")


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("<g/>", id="empty group"),
        pytest.param("<g><g/></g>", id="nested empty groups"),
        pytest.param('<g><rect width="5" height="5" display="none"/></g>', id="hidden"),
        pytest.param(
            '<g><rect width="5" height="5" visibility="hidden"/></g>', id="invisible"
        ),
    ],
)
def test_nested_svg_without_visible_content_is_converted(content):
    """A group with nothing to draw has no bounds, and svg2rlg() raised TypeError."""
    drawing = drawing_from_svg(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        f'<svg width="50" height="50">{content}</svg>'
        '<rect x="20" y="20" width="10" height="10"/></svg>'
    )
    assert drawing is not None
    assert drawing.getBounds() == pytest.approx((15, 52.5, 22.5, 60))
    assert renderPDF.drawToString(drawing).startswith(b"%PDF")


@pytest.mark.parametrize("content", ["<g/>", "<g><g/></g>"])
def test_clip_path_in_bounding_box_units_of_a_group_without_content(content):
    """The bounding box of a group with no content is none, which is no area."""
    drawing = drawing_from_svg(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<clipPath id="c" clipPathUnits="objectBoundingBox">'
        '<rect width="1" height="1"/></clipPath>'
        f'<g clip-path="url(#c)">{content}</g>'
        '<rect x="20" y="20" width="10" height="10"/></svg>'
    )
    assert drawing is not None
    assert renderPDF.drawToString(drawing).startswith(b"%PDF")
