"""Basic shapes: rectangles, lines, polylines and polygons."""

import io

import pytest
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import (
    Line,
    Polygon,
    PolyLine,
)
from reportlab.lib import colors

from svglib import svglib
from svglib.svglib import ClippingPath
from tests.utils import (
    drawing_from_svg,
    minimal_svg_node,
    rect_radii,
)


class TestRectNode:
    def test_rx_ry(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<rect rx="10" ry="4" width="10" height="3" x="0" y="0"/>'
        )
        rect = converter.convertRect(node)
        # rx/ry cannot be more than half the rect lengths.
        assert rect_radii(rect) == (5, 1.5)

    def test_rx_ry_lonely(self):
        """If only rx or ry is present, the other default to the same value."""
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<rect rx="1.25" width="10" height="3" x="0" y="0"/>')
        rect = converter.convertRect(node)
        assert rect.ry == 1.25
        node = minimal_svg_node('<rect ry="1" width="10" height="3" x="0" y="0"/>')
        rect = converter.convertRect(node)
        assert rect.rx == 1

    def test_strokewidth_0(self):
        """
        When strokeWidth = 0, we force strokeColor to None to avoid the stroke
        to be displayed.
        """
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<rect style="stroke: rgb(100, 84, 0); fill: rgb(255, 255, 255); '
            'fill-opacity: 1; stroke-width: 0;" width="135" height="86" x="10" y="10"/>'
        )
        rect = converter.convertShape("rect", node)
        assert rect.strokeColor is None


class TestEllipseNode:
    @staticmethod
    def radii(attributes):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(f'<ellipse cx="50" cy="50" {attributes}/>')
        ellipse = converter.convertEllipse(node)
        return ellipse.rx, ellipse.ry

    def test_missing_radius_is_the_other_one(self):
        assert self.radii('rx="30"') == (30, 30)
        assert self.radii('ry="20"') == (20, 20)

    def test_both_radii(self):
        assert self.radii('rx="30" ry="10"') == (30, 10)
        # an explicit 0 is kept: the ellipse is not drawn
        assert self.radii('rx="30" ry="0"') == (30, 0)

    def test_no_radius(self):
        assert self.radii("") == (0, 0)


class TestLineNode:
    def test_length_zero(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<line stroke="#000000" x1="10" y1="20" x2="10" y2="20" />'
        )
        line = converter.convertLine(node)
        assert isinstance(line, Line)

        # Force a slight change in the first coordinate, so it's not invisible.
        assert line.x1 != 10

    def test_length_not_zero(self):
        """No change needed when length is not zero."""
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<line stroke="#000000" x1="10" y1="20" x2="10" y2="30" />'
        )
        line = converter.convertLine(node)
        assert isinstance(line, Line)

        assert line.x1 == 10


class TestPolylineNode:
    def test_filling(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<polyline fill="none" stroke="#000000" '
            'points="10,50,35,150,60,50,85,150,110,50,135,150" />'
        )
        polyline = converter.convertPolyline(node)
        assert isinstance(polyline, PolyLine)

        # svglib simulates polyline filling by a fake polygon.
        node = minimal_svg_node(
            '<polyline fill="#fff" stroke="#000000" '
            'points="10,50,35,150,60,50,85,150,110,50,135,150" />'
        )
        group = converter.convertPolyline(node)
        assert isinstance(group.contents[0], Polygon)
        assert group.contents[0].fillColor == colors.white
        assert isinstance(group.contents[1], PolyLine)

    def test_length_zero(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<polyline fill="none" stroke="#000000" points="10,50,10,50" />'
        )
        polyline = converter.convertPolyline(node)
        assert isinstance(polyline, PolyLine)

        # Force a slight change in the first coordinate, so it's not invisible.
        assert polyline.points[0] != 10

    def test_odd_length(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<polyline fill="none" stroke="#000000" points="10,50,10,50,10" />'
        )
        polyline = converter.convertPolyline(node)
        # the unpaired last coordinate is left out; the first one can be nudged
        assert polyline.points == pytest.approx([10, 50, 10, 50], abs=0.1)

    def test_single_coordinate(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<polyline points="10" />')
        assert converter.convertPolyline(node) is None


@pytest.mark.parametrize("name", ["polygon", "polyline"])
@pytest.mark.parametrize(
    "points,expected",
    [
        ("10-10 90-10 50 80", [10, -10, 90, -10, 50, 80]),
        ("10+20 30+40", [10, 20, 30, 40]),
        ("10.5.5 20.5.5", [10.5, 0.5, 20.5, 0.5]),
        ("1e1-1E1 2e+1,3e-0", [10, -10, 20, 3]),
    ],
)
def test_points_without_separators(name, points, expected):
    converter = svglib.Svg2RlgShapeConverter(None)
    node = minimal_svg_node(f'<{name} fill="none" points="{points}" />')
    convert = {
        "polygon": converter.convertPolygon,
        "polyline": converter.convertPolyline,
    }[name]
    # the first coordinate can be nudged to keep a closed shape visible
    assert convert(node).points == pytest.approx(expected, abs=0.1)


@pytest.mark.parametrize("name", ["polygon", "polyline"])
@pytest.mark.parametrize(
    "points,expected",
    [
        ("10 20 30 40 abc 50 60", [10, 20, 30, 40]),
        ("10 20 30 40 50 abc", [10, 20, 30, 40]),
        ("10 20 30 40 50 60 70 abc 80 90", [10, 20, 30, 40, 50, 60]),
        ("10 20 abc 30 40", [10, 20]),
    ],
)
def test_points_up_to_an_invalid_value(name, points, expected):
    """The points are drawn up to the first value that is not a number."""
    converter = svglib.Svg2RlgShapeConverter(None)
    node = minimal_svg_node(f'<{name} fill="none" points="{points}" />')
    convert = {
        "polygon": converter.convertPolygon,
        "polyline": converter.convertPolyline,
    }[name]
    assert convert(node).points == pytest.approx(expected, abs=0.1)


@pytest.mark.parametrize("name", ["polygon", "polyline"])
@pytest.mark.parametrize("points", ["abc", "a b c d", "abc 10 20", "10 abc"])
def test_points_without_a_valid_pair(name, points):
    converter = svglib.Svg2RlgShapeConverter(None)
    node = minimal_svg_node(f'<{name} fill="none" points="{points}" />')
    convert = {
        "polygon": converter.convertPolygon,
        "polyline": converter.convertPolyline,
    }[name]
    assert convert(node) is None


@pytest.mark.parametrize(
    "transform,expected",
    [
        ("translate(50-5)", [("translate", (50.0, -5.0))]),
        ("translate(.5.5)", [("translate", (0.5, 0.5))]),
        ("rotate(90-5-5)", [("rotate", (90.0, -5.0, -5.0))]),
        ("matrix(1 0 0 1 20-5)", [("matrix", (1.0, 0.0, 0.0, 1.0, 20.0, -5.0))]),
        ("scale(1e-1+2)", [("scale", (0.1, 2.0))]),
    ],
)
def test_transform_numbers_without_separators(transform, expected):
    assert svglib.AttributeConverter().convertTransform(transform) == expected


class TestPolygonNode:
    def test_length_zero(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<polygon fill="none" stroke="#000000" points="10,50,10,50" />'
        )
        polygon = converter.convertPolygon(node)
        assert isinstance(polygon, Polygon)

        # Force a slight change in the first coordinate, so it's not invisible.
        assert polygon.points[0] != 10

    def test_odd_length(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<polygon fill="none" stroke="#000000" points="10,50,10,50,10" />'
        )
        polygon = converter.convertPolygon(node)
        # the unpaired last coordinate is left out; the first one can be nudged
        assert polygon.points == pytest.approx([10, 50, 10, 50], abs=0.1)

    def test_single_coordinate(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<polygon points="10" />')
        assert converter.convertPolygon(node) is None


@pytest.mark.parametrize(
    "element",
    [
        '<rect width="abc" height="5"/>',
        '<rect x="5xx" width="5" height="5"/>',
        '<rect width="5" height="5" rx="auto" ry="2"/>',
        '<circle cx="abc" r="5"/>',
        '<ellipse rx="abc" ry="5"/>',
        '<line x1="abc" x2="5" stroke="red"/>',
        '<svg width="abc" height="5"><rect width="5" height="5"/></svg>',
    ],
)
def test_invalid_length_does_not_stop_the_conversion(element, caplog):
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        f'{element}<rect width="7" height="7"/></svg>'
    )
    drawing = svglib.svg2rlg(io.BytesIO(svg.encode()))
    renderPDF.drawToString(drawing)
    assert "Ignoring invalid length" in caplog.text


@pytest.mark.parametrize(
    "upper,lower",
    [("40PX", "40px"), ("100Q", "100q"), ("3EM", "3em"), ("0.5IN", "0.5in")],
)
def test_length_units_in_any_case(upper, lower):
    converter = svglib.Svg2RlgAttributeConverter()
    assert converter.convertLength(upper) == converter.convertLength(lower)


class TestNegativeSize:
    @pytest.mark.parametrize(
        "shape",
        [
            '<rect width="-40" height="40"/>',
            '<rect width="40" height="-40"/>',
            '<circle cx="50" cy="50" r="-30"/>',
            '<ellipse cx="50" cy="50" rx="-30" ry="-20"/>',
            '<ellipse cx="50" cy="50" rx="-30"/>',
        ],
    )
    def test_shape_with_a_negative_size_is_not_drawn(self, shape):
        drawing = drawing_from_svg(f'<svg width="100" height="100">{shape}</svg>')
        assert drawing.contents[0].contents == []

    @pytest.mark.parametrize(
        "shape",
        ['<rect width="-40" height="40"/>', '<circle cx="50" cy="50" r="-30"/>'],
    )
    def test_clippath_with_only_such_a_shape_clips_everything(self, shape):
        drawing = drawing_from_svg(
            f"""<svg width="100" height="100">
              <clipPath id="c">{shape}</clipPath>
              <rect width="100" height="100" clip-path="url(#c)"/>
            </svg>"""
        )
        clip = drawing.contents[0].contents[0].contents[0]
        assert isinstance(clip, ClippingPath)
        assert clip.points == [0, 0]

    @pytest.mark.parametrize(
        "radii, expected",
        [('rx="-10"', (0, 0)), ('rx="-10" ry="20"', (20, 20))],
    )
    def test_negative_radius_of_a_rect_is_ignored(self, radii, expected):
        drawing = drawing_from_svg(
            f"""<svg width="100" height="100">
              <rect width="60" height="60" {radii}/>
            </svg>"""
        )
        rect = drawing.contents[0].contents[0]
        assert (rect.rx, rect.ry) == expected

    @pytest.mark.parametrize("radii", ['rx="-30" ry="20"', 'rx="20" ry="-30"'])
    def test_negative_radius_of_an_ellipse_is_the_other_one(self, radii):
        drawing = drawing_from_svg(
            f'<svg width="100" height="100"><ellipse cx="50" cy="50" {radii}/></svg>'
        )
        ellipse = drawing.contents[0].contents[0]
        assert (ellipse.rx, ellipse.ry) == (20, 20)


class TestRectWithTwoRadii:
    """A rect with two different radii keeps both in the PDF."""

    SVG = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="120">'
        '<rect x="20" y="10" width="160" height="100" rx="40" ry="10"/></svg>'
    )

    def test_corners_have_both_radii(self):
        """The PDF renderer of ReportLab draws a Rect with rx for both radii."""
        shape = drawing_from_svg(self.SVG).contents[0].contents[0]
        assert shape.getBounds() == (20, 10, 180, 110)
        assert rect_radii(shape) == (40, 10)

    def test_pdf_has_both_radii(self):
        """The PDF renderer of ReportLab drew a Rect with rx for both radii."""
        import io
        import re

        from reportlab.graphics import renderPDF
        from reportlab.pdfgen.canvas import Canvas

        canvas = Canvas(io.BytesIO(), pageCompression=0)
        renderPDF.draw(drawing_from_svg(self.SVG), canvas, 0, 0)
        content = canvas.getpdfdata().decode("latin-1")
        # The right side is a line from the end of the top right corner, 10 units
        # below the top edge at y=10, to the start of the bottom right one, 10
        # units above the bottom edge at y=110, not 40 units.
        assert re.findall(r"\b180 ([\d.]+) l\b", content) == ["100"]

    def test_equal_radii_stay_a_rect(self):
        from reportlab.graphics.shapes import Rect

        shape = (
            drawing_from_svg(self.SVG.replace('ry="10"', 'ry="40"'))
            .contents[0]
            .contents[0]
        )
        assert isinstance(shape, Rect)
        assert (shape.rx, shape.ry) == (40, 40)


def _paint_layers(content):
    """Return what each shape of a drawing paints, in the order of painting."""
    layers = []
    pending = [drawing_from_svg(content)]
    while pending:
        item = pending.pop()
        if hasattr(item, "contents") and not isinstance(item, ClippingPath):
            pending.extend(reversed(item.contents))
            continue
        painted = item.getProperties()
        fill = painted.get("fillColor") is not None
        stroke = painted.get("strokeColor") is not None
        if fill or stroke:
            layers.append("both" if fill and stroke else "fill" if fill else "stroke")
    return layers


def _svg_with(content):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        f"{content}</svg>"
    )


RECT = (
    'x="20" y="20" width="60" height="60" fill="#e33" stroke="#06c" stroke-width="16"'
)


@pytest.mark.parametrize(
    "paint_order, expected",
    [
        pytest.param(None, ["both"], id="none"),
        pytest.param("normal", ["both"], id="normal"),
        pytest.param("fill stroke", ["both"], id="fill-stroke"),
        pytest.param("fill", ["both"], id="fill"),
        pytest.param("markers", ["both"], id="markers"),
        pytest.param("markers fill", ["both"], id="markers-fill"),
        pytest.param("stroke", ["stroke", "fill"], id="stroke"),
        pytest.param("stroke fill", ["stroke", "fill"], id="stroke-fill"),
        pytest.param("STROKE", ["stroke", "fill"], id="upper-case"),
        pytest.param("stroke markers", ["stroke", "fill"], id="stroke-markers"),
        pytest.param("markers stroke", ["stroke", "fill"], id="markers-stroke"),
        pytest.param("stroke bogus", ["both"], id="unknown-keyword"),
        pytest.param("stroke stroke", ["both"], id="repeated-keyword"),
        pytest.param("normal stroke", ["both"], id="normal-with-another"),
        pytest.param("bogus", ["both"], id="invalid"),
    ],
)
def test_paint_order_of_a_shape(paint_order, expected):
    attribute = "" if paint_order is None else f' paint-order="{paint_order}"'
    assert _paint_layers(_svg_with(f"<rect {RECT}{attribute}/>")) == expected


@pytest.mark.parametrize(
    "content, expected",
    [
        pytest.param(
            f'<rect {RECT} style="paint-order: stroke"/>',
            ["stroke", "fill"],
            id="style",
        ),
        pytest.param(
            f'<rect {RECT} style="paint-order: stroke !important"/>',
            ["stroke", "fill"],
            id="important",
        ),
        pytest.param(
            f'<style>.o {{ paint-order: stroke }}</style><rect class="o" {RECT}/>',
            ["stroke", "fill"],
            id="css-rule",
        ),
        pytest.param(
            f'<g paint-order="stroke"><rect {RECT}/></g>',
            ["stroke", "fill"],
            id="inherited",
        ),
        pytest.param(
            f'<g paint-order="stroke"><rect {RECT} paint-order="normal"/></g>',
            ["both"],
            id="inherited-overridden",
        ),
        pytest.param(
            f'<g paint-order="stroke"><rect {RECT}/><circle r="9" fill="#fc0"/></g>',
            ["stroke", "fill", "fill"],
            id="only-a-stroke-and-a-fill-are-split",
        ),
        pytest.param(
            '<rect x="20" y="20" width="60" height="60" fill="#e33" '
            'paint-order="stroke"/>',
            ["fill"],
            id="no-stroke",
        ),
        pytest.param(
            '<rect x="20" y="20" width="60" height="60" fill="none" stroke="#06c" '
            'paint-order="stroke"/>',
            ["stroke"],
            id="no-fill",
        ),
    ],
)
def test_paint_order_from_where_it_is_set(content, expected):
    assert _paint_layers(_svg_with(content)) == expected


@pytest.mark.parametrize(
    "element",
    [
        '<polyline points="15,80 50,15 85,80" {paint}/>',
        '<path d="M15 80 L50 15 L85 80" {paint}/>',
        '<path d="M10 10 L40 10 L40 40 M60 60 L90 60 L90 90 Z" {paint}/>',
    ],
)
def test_paint_order_of_shapes_drawn_in_two_layers(element):
    """The fill of these shapes is a copy, which is painted first by default."""
    paint = 'fill="#e33" stroke="#06c" stroke-width="10"'
    normal = _paint_layers(_svg_with(element.format(paint=paint)))
    stroke_first = _paint_layers(
        _svg_with(element.format(paint=paint + ' paint-order="stroke"'))
    )
    assert normal == ["fill", "stroke"]
    assert stroke_first == ["stroke", "fill"]


def test_paint_order_of_a_gradient_fill_is_left_alone():
    content = (
        '<defs><linearGradient id="g"><stop offset="0" stop-color="#e33"/>'
        '<stop offset="1" stop-color="#06c"/></linearGradient></defs>'
        '<rect x="20" y="20" width="60" height="60" fill="url(#g)" stroke="#000" '
        'stroke-width="8" paint-order="stroke"/>'
    )
    assert _paint_layers(_svg_with(content))
