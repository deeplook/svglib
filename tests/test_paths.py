"""Paths, arcs and clipping paths."""

import io
import time

import pytest
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import (
    _CLOSEPATH,
    _CURVETO,
    _LINETO,
    _MOVETO,
)
from reportlab.pdfgen.canvas import FILL_EVEN_ODD, FILL_NON_ZERO

from svglib import svglib, utils
from svglib.svglib import ClippingPath
from tests.utils import (
    check_mapping,
    drawing_from_svg,
    has_renderpm_backend,
    minimal_svg_node,
    svg_raster_difference,
)


def _walk(node):
    yield node
    for child in getattr(node, "contents", []):
        yield from _walk(child)


class TestPaths:
    """Testing path-related code."""

    @pytest.mark.parametrize(
        "path_data",
        [
            "L10 10 H90",
            "10 10 L20 20",
            ",M10 10 L20 20",
            "Z",
            "z M10 10 L20 20",
            "H5",
            "A 5 5 0 0 1 10 10",
            "none",
        ],
    )
    def test_path_without_a_first_moveto_is_not_drawn(self, path_data):
        drawing = drawing_from_svg(
            """<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
            <path d="%s"/><rect width="10" height="10"/></svg>"""
            % path_data
        )

        assert drawing.getBounds() == (0, 67.5, 7.5, 75)

    def test_path_with_whitespace_before_the_moveto_is_drawn(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<path d=" \t\n m10 10 h20"/>')

        assert converter.convertPath(node) is not None

    @pytest.mark.parametrize(
        "content",
        ['<path d="L10 10 H90 V90 Z"/>', "<path/>", '<path d="10 10"/><path d="Z"/>'],
    )
    def test_clip_path_with_only_paths_not_drawn_clips_everything(self, content):
        drawing = drawing_from_svg(
            """<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
            <clipPath id="c">%s</clipPath>
            <rect width="100" height="100" clip-path="url(#c)"/></svg>"""
            % content
        )

        clips = [item for item in _walk(drawing) if isinstance(item, ClippingPath)]
        assert [clip.points for clip in clips] == [[0, 0]]

    @pytest.mark.parametrize(
        "command,end",
        [
            ("l 20 20", (30, 30)),
            ("h 5", (15, 10)),
            ("v 5", (10, 15)),
            ("H 50", (50, 10)),
            ("V 50", (10, 50)),
            ("c 0 10 10 10 10 0", (20, 10)),
            ("s 10 10 10 0", (20, 10)),
            ("q 5 10 10 0", (20, 10)),
            ("t 10 0", (20, 10)),
            ("a 5 5 0 0 1 10 0", (20, 10)),
        ],
    )
    def test_command_after_closepath(self, command, end):
        """It starts at the start of the closed subpath, not at its last point."""
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            f'<path fill="none" d="M10 10 L30 10 30 30 z {command}"/>'
        )
        # the last item is the path itself, after the copy that only fills it
        path = converter.convertPath(node).contents[-1]
        assert path.points[-2:] == pytest.approx(end)
        closed_at = path.operators.index(_CLOSEPATH)
        assert path.operators[closed_at + 1] == _MOVETO
        assert path.points[6:8] == [10, 10]

    @pytest.mark.parametrize("command", ["A", "a"])
    @pytest.mark.parametrize(
        "parameters",
        ["10 10 +0 0 1 20 0", "10 10 0 0 1 +20 0", "10 10 0 0 1 20 +0"],
    )
    def test_arc_explicit_positive_sign(self, command, parameters):
        path = f"M0 0 {command} {parameters}"
        assert utils.normalise_svg_path(path) == utils.normalise_svg_path(
            path.replace("+", "")
        )

    def test_arc_flags_without_separators(self):
        """Flags are single characters and may be directly followed by numbers."""
        assert utils.split_arc_values("A", "10 10 0 0120 5") == [
            "A",
            [10.0, 10.0, 0.0, 0.0, 1.0, 20.0, 5.0],
        ]

    def test_arc_repeated_sequences(self):
        assert utils.split_arc_values("a", "1 2 3 0 1 4 5, 6,7 8 1,0 9 10") == [
            "a",
            [1.0, 2.0, 3.0, 0.0, 1.0, 4.0, 5.0],
            "a",
            [6.0, 7.0, 8.0, 1.0, 0.0, 9.0, 10.0],
        ]

    @pytest.mark.parametrize("digits", [60, 5000])
    def test_arc_with_long_digit_run_is_parsed_in_linear_time(self, digits):
        """A long run of digits must not cause catastrophic backtracking
        (GHSA-249c-7rgc-f52h). Malformed arcs are dropped, not an error."""
        assert utils.split_arc_values("A", "9" * digits) == []
        assert utils.normalise_svg_path("M0 0 A " + "9" * digits) == ["M", [0.0, 0.0]]

    def test_arc_stops_at_first_malformed_argument(self):
        assert utils.split_arc_values("A", "1 2 3 0 1 4 5 6 7") == [
            "A",
            [1.0, 2.0, 3.0, 0.0, 1.0, 4.0, 5.0],
        ]
        assert utils.split_arc_values("A", "1 2 3 2 1 4 5") == []
        assert utils.split_arc_values("A", "1 2 3 | 1 4 5") == []

    @pytest.mark.parametrize(
        "path_data, expected",
        [
            ("M10 10 L90 10 X 10 90 z", ["M", [10.0, 10.0], "L", [90.0, 10.0]]),
            ("M10 10 L90 10 # 20 20", ["M", [10.0, 10.0], "L", [90.0, 10.0]]),
            ("M10 10 L90 10 L5x0 20 z", ["M", [10.0, 10.0], "L", [90.0, 10.0]]),
            ("M10 10 L90 10 L50 x", ["M", [10.0, 10.0], "L", [90.0, 10.0]]),
            (
                "M1e1 10 L9E1 1e1 z",
                ["M", [10.0, 10.0], "L", [90.0, 10.0], "z", []],
            ),
        ],
    )
    def test_path_is_drawn_up_to_a_character_that_is_not_a_number(
        self, path_data, expected
    ):
        assert utils.normalise_svg_path(path_data) == expected

    def test_path_normalisation(self):
        "Test path normalisation."

        mapping = (
            ("", []),
            ("M10 20, L 30 40 ", ["M", [10, 20], "L", [30, 40]]),
            ("M10 20, L 40 40Z", ["M", [10, 20], "L", [40, 40], "Z", []]),
            (
                "M10 20, L 30 40 40 40Z",
                ["M", [10, 20], "L", [30, 40], "L", [40, 40], "Z", []],
            ),
            (
                "  M10 20,L30 40,40 40Z  ",
                ["M", [10, 20], "L", [30, 40], "L", [40, 40], "Z", []],
            ),
            (
                "  M 10 20, M 30 40, L 40 40, Z M 40 50, l 50 60, Z",
                [
                    "M",
                    [10, 20],
                    "M",
                    [30, 40],
                    "L",
                    [40, 40],
                    "Z",
                    [],
                    "M",
                    [40, 50],
                    "l",
                    [50, 60],
                    "Z",
                    [],
                ],
            ),
            (
                "  m 10 20, m 30 40, l 40 40, z",
                ["m", [10, 20], "m", [30, 40], "l", [40, 40], "z", []],
            ),
            (
                "  m 10,20 30,40, l 40 40, z ",
                ["m", [10, 20], "l", [30, 40], "l", [40, 40], "z", []],
            ),
            (
                "M 10,20 30,40, l 40 40, z",
                ["M", [10, 20], "L", [30, 40], "l", [40, 40], "z", []],
            ),
            (
                "M0,0 500,300M500,0 0,300",
                ["M", [0, 0], "L", [500, 300], "M", [500, 0], "L", [0, 300]],
            ),
            ("M10 20, l 5e-5,0", ["M", [10, 20], "l", [5e-5, 0]]),
            (
                "a1.518 1.518  0 011.195-.547 2.401,2.401,0,00-.602,-.297 ",
                [
                    "a",
                    [1.518, 1.518, 0, 0, 1, 1.195, -0.547],
                    "a",
                    [2.401, 2.401, 0, 0, 0, -0.602, -0.297],
                ],
            ),
            (
                (
                    "m246.026 120.178c-.558-.295-1.186-.768-1.395-1.054-.314-.438"
                    "-.132-.456 1.163-.104 2.318.629 3.814.383 5.298-.873l1.308"
                    "-1.103 1.54.784c.848.428 1.748.725 2.008.656.667-.176 2.05"
                    "-1.95 2.005-2.564-.054-.759.587-.568.896.264.615 1.631-.281 "
                    "3.502-1.865 3.918-.773.201-1.488.127-2.659-.281-1.438-.502"
                    "-1.684-.494-2.405.058-1.618 1.239-3.869 1.355-5.894.299z"
                ),
                [
                    "m",
                    [246.026, 120.178],
                    "c",
                    [-0.558, -0.295, -1.186, -0.768, -1.395, -1.054],
                    "c",
                    [-0.314, -0.438, -0.132, -0.456, 1.163, -0.104],
                    "c",
                    [2.318, 0.629, 3.814, 0.383, 5.298, -0.873],
                    "l",
                    [1.308, -1.103],
                    "l",
                    [1.54, 0.784],
                    "c",
                    [0.848, 0.428, 1.748, 0.725, 2.008, 0.656],
                    "c",
                    [0.667, -0.176, 2.05, -1.95, 2.005, -2.564],
                    "c",
                    [-0.054, -0.759, 0.587, -0.568, 0.896, 0.264],
                    "c",
                    [0.615, 1.631, -0.281, 3.502, -1.865, 3.918],
                    "c",
                    [-0.773, 0.201, -1.488, 0.127, -2.659, -0.281],
                    "c",
                    [-1.438, -0.502, -1.684, -0.494, -2.405, 0.058],
                    "c",
                    [-1.618, 1.239, -3.869, 1.355, -5.894, 0.299],
                    "z",
                    [],
                ],
            ),
            # scientific notation
            (
                "M 114.2,1.919e2 1e-4,22.5E-1",
                ["M", [114.2, 191.9], "L", [0.0001, 2.25]],
            ),
            (
                "a1518e-3 .1518E2  0 011.195E+2-.547",
                ["a", [1.518, 15.18, 0, 0, 1, 119.5, -0.547]],
            ),
        )
        failed = check_mapping(utils.normalise_svg_path, mapping)
        assert len(failed) == 0

    def test_relative_move_after_closepath(self):
        """
        A relative subpath is relative to the point *after* the previous
        closePath op (which is not recorded in path.points).
        """
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<path d="M0 0,0 1,1 1z m-1-1 0 1 1 0z"/>')
        # last point of this path should be 0 0
        path = converter.convertPath(node).contents[0]
        assert path.points[-2:] == [0, 0]

    def test_cubic_bezier_shorthand(self):
        # If there is no previous command or if the previous command was not
        # an C, c, S or s, assume the first control point is coincident with
        # the current point.
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<path d="M3,4c-0.5-0.25-1.3-0.77-1.3-1.8h2.5s0.04,0.46,0.04,1.48z"/>'
        )
        path = converter.convertPath(node).contents[0]
        assert path.operators == [_MOVETO, _CURVETO, _LINETO, _CURVETO, _CLOSEPATH]
        assert path.points == [
            3.0,
            4.0,
            2.5,
            3.75,
            1.7,
            3.23,
            1.7,
            2.2,
            4.2,
            2.2,
            4.2,
            2.2,
            4.24,
            2.66,
            4.24,
            3.68,
        ]

    def test_elliptical_arc(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node(
            '<path d="M334.500000 0.000000 A185.000000 185.000000 0 0 1 '
            "334.500000 0.000000 L334.500000 185.000000 A0.000000 0.000000 0 0 0 "
            '334.500000 185.000000 z"/>'
        )
        # First elliptical arc with identical start/end points, ignored
        path = converter.convertPath(node).contents[0]
        assert path.points == [334.5, 0.0, 334.5, 185.0, 334.5, 185.0]

    def test_unclosed_paths(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<path d="M0,0 4.5,3 0,6M4.5,3H9" id="W"/>')
        group = converter.convertPath(node)
        assert len(group.contents) == 2
        closed_path = group.contents[0]
        unclosed_path = group.contents[1]
        assert len(closed_path.points) == len(unclosed_path.points)
        assert closed_path.operators == [
            _MOVETO,
            _LINETO,
            _LINETO,
            _CLOSEPATH,
            _MOVETO,
            _LINETO,
            _CLOSEPATH,
        ]
        assert unclosed_path.operators == [_MOVETO, _LINETO, _LINETO, _MOVETO, _LINETO]

    def test_empty_path(self):
        converter = svglib.Svg2RlgShapeConverter(None)
        node = minimal_svg_node('<path id="W"/>')
        group = converter.convertPath(node)
        assert group is None

    def test_clipped_path(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink" width="660" height="480">
                <defs>
                    <path id="my-clipping-path" d="M99,176 L 110 170 112 172Z"/>
                    <rect id="my-clipping-rect" x="88.155" y="163" width="419.69"
                          height="20.68" fill="red" stroke="blue"/>
                </defs>
                <clipPath id="my-clip-path">
                    <use xlink:href="#my-clipping-path"/>
                </clipPath>
                <clipPath id="my-clip-rect">
                    <use xlink:href="#my-clipping-rect"/>
                </clipPath>
                <path clip-path="url(#my-clip-path)" d="M99,176 L 110 170 112 172Z"/>
                <path clip-path="url(#my-clip-rect)" d="M99,176 L 110 170 112 172Z"/>
            </svg>
        """
        )
        assert isinstance(
            drawing.contents[0].contents[0].contents[0], svglib.ClippingPath
        )
        # Clipping rect was converted to a path
        rect_clip = drawing.contents[0].contents[1].contents[0]
        assert isinstance(rect_clip, svglib.ClippingPath)
        # Fill and stroke properties are force-deleted.
        assert rect_clip.getProperties()["fillColor"] is None
        assert rect_clip.getProperties()["strokeColor"] is None

    @pytest.mark.parametrize(
        "clip_path",
        [
            'clip-path="url(#clip)"',
            "clip-path=\"url('#clip')\"",
            "clip-path='url(\"#clip\")'",
            'clip-path="url( #clip )"',
            'style="clip-path: url(#clip)"',
            # as in the CSS of Illustrator exports and svgo-optimized files
            'class="clipped"',
        ],
    )
    def test_clipping_path_reference(self, clip_path):
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <style>.clipped {{ clip-path: url(#clip); }}</style>
                <clipPath id="clip"><rect width="10" height="10"/></clipPath>
                <path {clip_path} d="M0,0 L 50 0 50 50Z"/>
            </svg>
        """
        )
        assert isinstance(self.find_clipping(drawing), ClippingPath)

    @pytest.mark.parametrize(
        "clip",
        [
            pytest.param('<clipPath id="clip"/>', id="empty"),
            pytest.param(
                '<clipPath id="clip">  <!-- no shape --></clipPath>', id="comment"
            ),
        ],
    )
    def test_clipping_path_without_shapes_clips_everything(self, clip):
        """The shape is clipped away, as in browsers, not drawn without a clip."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                {clip}
                <path clip-path="url(#clip)" d="M0,0 L 50 0 50 50Z"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert isinstance(clipping, ClippingPath)
        # a path without area, as ReportLab ignores one without points
        assert clipping.points == [0, 0]
        assert clipping.operators == [_MOVETO, _CLOSEPATH]

    @pytest.mark.parametrize(
        "hidden",
        [
            pytest.param('display="none"', id="display"),
            pytest.param('style="display: none"', id="display-style"),
            pytest.param('visibility="hidden"', id="visibility"),
            pytest.param('class="off"', id="css-rule"),
        ],
    )
    @pytest.mark.parametrize(
        ("visible", "bounds"),
        [
            ('<rect width="20" height="30"/>', (0, 0, 20, 30)),
            # nothing is left, so everything is clipped away
            ("", (0, 0, 0, 0)),
        ],
    )
    def test_clipping_path_skips_hidden_children(self, hidden, visible, bounds):
        """A hidden child of a <clipPath> added to the clipping path."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <style>.off {{ visibility: hidden }}</style>
                <clipPath id="clip">
                    <rect x="50" width="40" height="90" {hidden}/>{visible}
                </clipPath>
                <path clip-path="url(#clip)" d="M0,0 H 100 V 100 Z"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert clipping.getBounds() == pytest.approx(bounds)

    @pytest.mark.parametrize(
        "polyline",
        [
            pytest.param('<polyline points="0,0 20,0 20,20"/>', id="default-fill"),
            pytest.param(
                '<polyline fill="none" points="0,0 20,0 20,20"/>', id="fill-none"
            ),
        ],
    )
    def test_clipping_path_polyline_clips_to_area(self, polyline):
        """A <polyline> inside <clipPath> clips to its implicitly closed fill area."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="clip">{polyline}</clipPath>
                <rect width="50" height="50" clip-path="url(#clip)"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert isinstance(clipping, ClippingPath)
        assert clipping.operators[-1] == _CLOSEPATH
        assert len(clipping.points) == 6

    @pytest.mark.parametrize(
        "clip",
        [
            pytest.param(
                '<clipPath id="clip"><line x1="0" y1="0" x2="20" y2="20"/></clipPath>',
                id="line",
            ),
            pytest.param(
                '<clipPath id="clip"><g>'
                '<line x1="0" y1="0" x2="20" y2="20"/>'
                "</g></clipPath>",
                id="line-in-group",
            ),
        ],
    )
    def test_clipping_path_line_clips_everything(self, clip):
        """A <line> inside <clipPath> has no area and clips everything away."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                {clip}
                <rect width="50" height="50" clip-path="url(#clip)"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert isinstance(clipping, ClippingPath)
        assert clipping.points == [0, 0]
        assert clipping.operators == [_MOVETO, _CLOSEPATH]

    def test_clipping_path_line_and_rect_clips_to_rect(self):
        """A <line> alongside another shape does not drop the valid shape clip."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="clip">
                    <line x1="0" y1="0" x2="20" y2="20"/>
                    <rect x="0" y="0" width="25" height="25"/>
                </clipPath>
                <rect width="50" height="50" clip-path="url(#clip)"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert isinstance(clipping, ClippingPath)
        assert max(clipping.points) == 25

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(
                '<polygon points="0,0 20,0 20,20"/>'
                '<polyline fill="none" points="30,0 50,0 50,20"/>',
                id="direct",
            ),
            pytest.param(
                '<g><polygon points="0,0 20,0 20,20"/>'
                '<polyline fill="none" points="30,0 50,0 50,20"/></g>',
                id="group",
            ),
            pytest.param(
                '<use href="#g"/>',
                id="use-of-group",
            ),
        ],
    )
    def test_clipping_path_polygon_next_to_a_polyline_keeps_both(self, content):
        """A polyline is only skipped when it is the copy of a filled polyline."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <defs><g id="g">
                  <polygon points="0,0 20,0 20,20"/>
                  <polyline fill="none" points="30,0 50,0 50,20"/>
                </g></defs>
                <clipPath id="clip">{content}</clipPath>
                <rect width="50" height="50" clip-path="url(#clip)"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert isinstance(clipping, ClippingPath)
        # two triangles, each a moveto, two linetos and a closepath
        assert len(clipping.points) == 12
        assert clipping.operators.count(_CLOSEPATH) == 2

    def test_clipping_path_filled_polyline_is_used_once(self):
        """The polygon copy of a filled polyline is not added twice."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <defs><g id="g"><polyline points="0,0 20,0 20,20"/></g></defs>
                <clipPath id="clip"><use href="#g"/></clipPath>
                <rect width="50" height="50" clip-path="url(#clip)"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert isinstance(clipping, ClippingPath)
        assert len(clipping.points) == 6

    @pytest.mark.parametrize(
        "clip_path", ['clip-path="none"', 'style="clip-path: none"']
    )
    def test_clipping_path_none(self, clip_path):
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="clip"><rect width="10" height="10"/></clipPath>
                <g clip-path="url(#clip)"><path {clip_path} d="M0,0 L 50 0 50 50Z"/></g>
            </svg>
        """
        )
        group = drawing.contents[0].contents[0]
        # The clip of the group applies, the child does not get one of its own
        assert isinstance(group.contents[0], ClippingPath)
        assert self.find_clipping(group.contents[1]) is None

    @pytest.mark.parametrize(
        ("element", "bounds"),
        [
            pytest.param(
                '<rect x="20" y="10" width="100" height="60" clip-path="url(#clip)"/>',
                (45, 25, 95, 55),
                id="rect",
            ),
            pytest.param(
                '<circle cx="50" cy="40" r="20" clip-path="url(#clip)"/>',
                (40, 30, 60, 50),
                id="circle",
            ),
            pytest.param(
                """<g clip-path="url(#clip)">
                    <rect x="20" y="10" width="40" height="20"/>
                    <rect x="60" y="30" width="60" height="40"/>
                </g>""",
                (45, 25, 95, 55),
                id="group",
            ),
            pytest.param(
                '<rect x="20" y="10" width="100" height="60" clip-path="url(#user)"/>',
                (0.25, 0.25, 0.75, 0.75),
                id="user-space-units",
            ),
        ],
    )
    def test_clipping_path_in_bounding_box_units(self, element, bounds):
        """The coordinates of the clipPath are fractions of the bounding box."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="200" height="100">
                <clipPath id="clip" clipPathUnits="objectBoundingBox">
                    <rect x="0.25" y="0.25" width="0.5" height="0.5"/>
                </clipPath>
                <clipPath id="user">
                    <rect x="0.25" y="0.25" width="0.5" height="0.5"/>
                </clipPath>
                {element}
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert isinstance(clipping, ClippingPath)
        assert clipping.getBounds() == pytest.approx(bounds)

    @pytest.mark.parametrize(
        ("units", "transform", "size", "bounds"),
        [
            ("userSpaceOnUse", "translate(30 20)", 30, (30, 20, 60, 50)),
            ("userSpaceOnUse", "scale(2)", 30, (0, 0, 60, 60)),
            # the transform is in user units, after the bounding box is applied
            ("objectBoundingBox", "translate(10)", 0.5, (20, 10, 60, 40)),
            ("objectBoundingBox", "scale(2 1)", 0.5, (20, 10, 100, 40)),
        ],
    )
    def test_clipping_path_transform_attribute(self, units, transform, size, bounds):
        """The transform of a <clipPath> was ignored."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="clip" clipPathUnits="{units}" transform="{transform}">
                    <rect width="{size}" height="{size}"/>
                </clipPath>
                <rect x="10" y="10" width="80" height="60" clip-path="url(#clip)"/>
                <rect x="10" y="10" width="80" height="60" clip-path="url(#clip)"/>
            </svg>
        """
        )
        first, second = self.find_all_clippings(drawing)
        assert first.getBounds() == pytest.approx(bounds)
        assert second.getBounds() == pytest.approx(bounds)

    def test_clipping_path_in_bounding_box_units_without_area(self):
        """An element without width or height has no bounding box: it is not drawn."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="clip" clipPathUnits="objectBoundingBox">
                    <rect width="1" height="1"/>
                </clipPath>
                <line x1="10" y1="20" x2="90" y2="20" stroke="red"
                      clip-path="url(#clip)"/>
            </svg>
        """
        )
        clipping = self.find_clipping(drawing)
        assert clipping.points == [0, 0]
        assert clipping.operators == [_MOVETO, _CLOSEPATH]

    def test_elements_with_the_same_clip_path_share_its_points(self):
        """A large clip path is not copied for each element that refers to it."""
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
                <clipPath id="c"><path d="M0 0h10v10h-10z"/></clipPath>
                <rect width="5" height="5" clip-path="url(#c)"/>
                <rect width="6" height="6" clip-path="url(#c)"/>
                <rect width="7" height="7" clip-path="url(#c)"/>
            </svg>
            """
        )
        clippings = self.find_all_clippings(drawing)
        assert len(clippings) == 3
        assert clippings[0] is not clippings[1]
        assert clippings[0].points is clippings[1].points is clippings[2].points
        assert clippings[0].operators is clippings[1].operators
        assert clippings[0].points == [0, 0, 10, 0, 10, 10, 0, 10]

    def test_clip_path_of_many_elements_takes_little_time(self):
        """2000 elements with a clip path of 8000 segments took ten seconds.

        Each copied and checked the 16,000 numbers of the points. The limit is far
        above the time it takes now (under a second).
        """
        import time

        start = time.perf_counter()
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            '<style>rect{clip-path:url(#c)}</style><clipPath id="c">'
            '<path d="M0 0'
            + "h1" * 8000
            + 'z"/></clipPath>'
            + '<rect width="1" height="1"/>' * 2000
            + "</svg>"
        )
        elapsed = time.perf_counter() - start
        assert len(self.find_all_clippings(drawing)) == 2000
        assert elapsed < 30

    def find_all_clippings(self, item):
        if isinstance(item, ClippingPath):
            return [item]
        found = []
        for child in getattr(item, "contents", []):
            found.extend(self.find_all_clippings(child))
        return found

    @pytest.mark.parametrize(
        "element",
        [
            pytest.param(
                '<rect width="50" height="50" clip-path="url(#b)"/>', id="rect"
            ),
            pytest.param(
                '<g clip-path="url(#b)"><rect width="50" height="50"/></g>', id="group"
            ),
            pytest.param(
                '<switch clip-path="url(#b)"><rect width="50" height="50"/></switch>',
                id="switch",
            ),
            pytest.param(
                '<defs><rect id="r" width="50" height="50"/></defs>'
                '<use href="#r" clip-path="url(#b)"/>',
                id="use",
            ),
        ],
    )
    def test_clipping_path_with_a_clip_path_is_clipped_by_it(self, element):
        """The clip-path of a <clipPath> clips it: the element is inside both."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="a"><rect width="70" height="100"/></clipPath>
                <clipPath id="b" clip-path="url(#a)">
                    <rect width="100" height="40"/>
                </clipPath>
                {element}
            </svg>
        """
        )
        outer, inner = self.find_all_clippings(drawing)
        assert outer.getBounds() == pytest.approx((0, 0, 70, 100))
        assert inner.getBounds() == pytest.approx((0, 0, 100, 40))

    def test_clipping_path_with_a_clip_path_in_bounding_box_units(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="a" clipPathUnits="objectBoundingBox">
                    <rect width="0.5" height="1"/>
                </clipPath>
                <clipPath id="b" clip-path="url(#a)">
                    <rect width="100" height="40"/>
                </clipPath>
                <rect x="20" y="20" width="60" height="60" clip-path="url(#b)"/>
            </svg>
        """
        )
        outer, inner = self.find_all_clippings(drawing)
        assert outer.getBounds() == pytest.approx((20, 20, 50, 80))
        assert inner.getBounds() == pytest.approx((0, 0, 100, 40))

    @pytest.mark.parametrize(
        ("ref", "bounds"),
        [
            # a refers to b and b to a: the link that comes back is not followed
            ("a", [(0, 0, 100, 40), (0, 0, 70, 100)]),
            ("b", [(0, 0, 70, 100), (0, 0, 100, 40)]),
            # c refers to itself
            ("c", [(0, 0, 100, 40)]),
        ],
    )
    def test_clipping_paths_that_refer_to_each_other(self, ref, bounds):
        """A reference cycle does not recurse for ever."""
        drawing = drawing_from_svg(
            f"""
            <?xml version="1.0"?>
            <svg version="1.1" xmlns="http://www.w3.org/2000/svg"
                 width="100" height="100">
                <clipPath id="a" clip-path="url(#b)">
                    <rect width="70" height="100"/>
                </clipPath>
                <clipPath id="b" clip-path="url(#a)">
                    <rect width="100" height="40"/>
                </clipPath>
                <clipPath id="c" clip-path="url(#c)">
                    <rect width="100" height="40"/>
                </clipPath>
                <rect width="50" height="50" clip-path="url(#{ref})"/>
            </svg>
        """
        )
        clippings = self.find_all_clippings(drawing)
        assert [c.getBounds() for c in clippings] == [
            pytest.approx(expected) for expected in bounds
        ]

    @staticmethod
    def chain_svg(length, references=1):
        """An SVG with a chain of clipPath, each one clipped by the next one."""
        clip_paths = "".join(
            f'<clipPath id="c{i}"'
            + (f' clip-path="url(#c{i + 1})"' if i + 1 < length else "")
            + f'><rect width="{100 - i % 50}" height="100"/></clipPath>'
            for i in range(length)
        )
        rects = '<rect width="50" height="50" clip-path="url(#c0)"/>' * references
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
            f"{clip_paths}{rects}</svg>"
        )

    def test_clip_path_chain_longer_than_the_limit(self, caplog):
        """A link past the limit is ignored with a warning, the others still clip."""
        length = svglib.MAX_CLIP_PATH_CHAIN + 8
        drawing = drawing_from_svg(self.chain_svg(length))
        clippings = self.find_all_clippings(drawing)
        assert len(clippings) == svglib.MAX_CLIP_PATH_CHAIN
        # the outer one comes first: the links that were followed are c0 to c31
        widths = [c.getBounds()[2] for c in clippings]
        assert widths == [100 - i for i in reversed(range(svglib.MAX_CLIP_PATH_CHAIN))]
        assert "Ignoring the clipping path with id c32" in caplog.text

    def test_clip_path_chain_much_longer_than_the_recursion_limit(self):
        drawing = drawing_from_svg(self.chain_svg(3000))
        assert len(self.find_all_clippings(drawing)) == svglib.MAX_CLIP_PATH_CHAIN

    def test_clip_path_chain_as_long_as_the_limit_is_not_cut(self, caplog):
        length = svglib.MAX_CLIP_PATH_CHAIN
        drawing = drawing_from_svg(self.chain_svg(length))
        assert len(self.find_all_clippings(drawing)) == length
        assert "Ignoring the clipping path" not in caplog.text

    def test_clip_path_chain_referenced_by_many_elements(self, monkeypatch):
        """Each reference is clipped by the whole chain, which is built only once."""
        built = []
        references = 200
        length = 5
        renderer_class = svglib.SvgRenderer
        original_build = renderer_class._build_clippath

        def counting_build(self, ref, *args, **kwargs):
            built.append(ref)
            return original_build(self, ref, *args, **kwargs)

        monkeypatch.setattr(renderer_class, "_build_clippath", counting_build)
        drawing = drawing_from_svg(self.chain_svg(length, references))
        clippings = self.find_all_clippings(drawing)
        assert len(clippings) == references * length
        assert sorted(built) == sorted(f"c{i}" for i in range(length))

    def find_clipping(self, item):
        if isinstance(item, ClippingPath):
            return item

        if hasattr(item, "contents"):
            for child in item.contents:
                result = self.find_clipping(child)
                if result:
                    return result

        return None

    def test_clipping_path_with_transform(self):
        clipping_paths = [
            '<rect transform="scale(0.5, 0.5)" height="100" width="100" x="0" y="0"/>',
            '<rect transform="scale(0.5, 0.5)" height="100" width="100" x="0" y="0" '
            + 'rx="20" ry="20"/>',
            '<path transform="scale(0.5, 0.5)" d="M 0 0 H 100 V 100 H 0 Z"/>',
            '<circle transform="scale(0.5, 0.5)" cx="50" cy="50" r="50"/>',
            '<ellipse transform="scale(0.5, 0.5)" cx="50" cy="50" rx="50" ry="50"/>',
            '<polygon transform="scale(0.5, 0.5)" points="0,100 50,25 50,75 100,0" />',
        ]

        for clipping_path in clipping_paths:
            drawing = drawing_from_svg(f"""
                <svg namespace="http://www.w3.org/XML/1998/namespace"
                     xmlns="http://www.w3.org/2000/svg"
                     xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1"
                     viewBox="0 0 100 50" width="100" height="50">

                    <defs>
                        <clipPath id="clip-1">
                            {clipping_path}
                        </clipPath>
                    </defs>
                    <g>
                        <g clip-path="url(#clip-1)">
                            <path fill="green" d="M 0 0 H 50 V 50 H 0 Z"/>
                            <path fill="red" d="M 50 0 H 100 V 50 H 50 Z"/>
                        </g>
                    </g>
                </svg>
            """)

            clipping = self.find_clipping(drawing)

            assert clipping is not None
            assert max(clipping.points) == 50
            assert clipping.fillMode == FILL_NON_ZERO

    def test_clipping_path_with_transform_url(self):
        clipping_paths = [
            '<rect id="clip-shape" transform="scale(0.5, 0.5)" '
            + 'height="100" width="100" x="0" y="0"/>',
            '<rect id="clip-shape" transform="scale(0.5, 0.5)" '
            + 'height="100" width="100" x="0" y="0" rx="20" ry="20"/>',
            '<path id="clip-shape" transform="scale(0.5, 0.5)" '
            + 'd="M 0 0 H 100 V 100 H 0 Z"/>',
            '<circle id="clip-shape" transform="scale(0.5, 0.5)" '
            + 'cx="50" cy="50" r="50"/>',
            '<ellipse id="clip-shape" transform="scale(0.5, 0.5)" '
            + 'cx="50" cy="50" rx="50" ry="50"/>',
            '<polygon id="clip-shape" transform="scale(0.5, 0.5)" '
            + 'points="0,100 50,25 50,75 100,0" />',
        ]

        for clipping_path in clipping_paths:
            drawing = drawing_from_svg(f"""
                <svg namespace="http://www.w3.org/XML/1998/namespace"
                     xmlns="http://www.w3.org/2000/svg"
                     xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1"
                     viewBox="0 0 100 50" width="100" height="50">

                    <defs>
                        {clipping_path}
                        <clipPath id="clip-1">
                            <use xlink:href="#clip-shape"/>
                        </clipPath>
                    </defs>
                    <g>
                        <g clip-path="url(#clip-1)">
                            <path fill="green" d="M 0 0 H 50 V 50 H 0 Z"/>
                            <path fill="red" d="M 50 0 H 100 V 50 H 50 Z"/>
                        </g>
                    </g>
                </svg>
            """)

            clipping = self.find_clipping(drawing)

            assert clipping is not None
            assert max(clipping.points) == 50
            assert clipping.fillMode == FILL_NON_ZERO

    def test_clipping_path_fill_rule(self):
        clipping_paths = [
            '<rect clip-rule="evenodd" height="100" width="100" x="0" y="0"/>',
            '<rect clip-rule="evenodd" height="100" width="100" x="0" y="0" rx="20" '
            + 'ry="20"/>',
            '<path clip-rule="evenodd" d="M 0 0 H 100 V 100 H 0 Z"/>',
            '<circle clip-rule="evenodd" cx="50" cy="50" r="50"/>',
            '<ellipse clip-rule="evenodd" cx="50" cy="50" rx="50" ry="50"/>',
            '<polygon clip-rule="evenodd" points="0,100 50,25 50,75 100,0" />',
        ]

        for clipping_path in clipping_paths:
            drawing = drawing_from_svg(f"""
                <svg namespace="http://www.w3.org/XML/1998/namespace"
                     xmlns="http://www.w3.org/2000/svg"
                     xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1"
                     viewBox="0 0 100 50" width="100" height="50">

                    <defs>
                        <clipPath id="clip-1">
                            {clipping_path}
                        </clipPath>
                    </defs>
                    <g clip-path="url(#clip-1)">
                        <path fill="green" d="M 0 0 H 50 V 50 H 0 Z"/>
                    </g>
                </svg>
            """)

            clipping = self.find_clipping(drawing)
            assert clipping.fillMode == FILL_EVEN_ODD

    @pytest.mark.parametrize("value", ["EVENODD", " EvenOdd "])
    def test_clipping_path_fill_rule_in_any_case(self, value):
        drawing = drawing_from_svg(f"""
            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"
                 width="100" height="50">
                <defs>
                    <clipPath id="clip-1">
                        <rect clip-rule="{value}" height="100" width="100"/>
                    </clipPath>
                </defs>
                <g clip-path="url(#clip-1)">
                    <path fill="green" d="M 0 0 H 50 V 50 H 0 Z"/>
                </g>
            </svg>
        """)

        assert self.find_clipping(drawing).fillMode == FILL_EVEN_ODD

    @pytest.mark.skipif(not has_renderpm_backend(), reason="needs a renderPM backend")
    def test_clipping_path_with_transform_visual(self):
        test_files = [
            "path",
            "rect",
            "rounded-rect",
            "path-no-transform",
            "ellipse",
            "circle",
            "polygon",
            "double-path",
            "overlapping-double-path",
            "overlapping-double-path-inset",
            "multi-path-fill-rule",
        ]

        for test_file in test_files:
            svg = f"clipping/{test_file}.svg"
            raster = f"clipping/{test_file}.png"

            assert svg_raster_difference(svg, raster, 4 / 3) == 0

    @pytest.mark.skipif(not has_renderpm_backend(), reason="needs a renderPM backend")
    @pytest.mark.xfail(reason="Mixed clip-rule clipping paths are not supported")
    def test_mixed_fill_rules(self):
        test_files = [
            "mixed-fill-rule",
        ]

        for test_file in test_files:
            svg = f"clipping/{test_file}.svg"
            raster = f"clipping/{test_file}.png"

            assert svg_raster_difference(svg, raster, 4 / 3) == 0


@pytest.mark.parametrize(
    "path,expected",
    [
        ("M10", []),
        ("M10 10 L60", ["M", [10, 10]]),
        ("M10 10 L60 10 70", ["M", [10, 10], "L", [60, 10]]),
        ("M10 10 L60 10 L70 Z", ["M", [10, 10], "L", [60, 10]]),
        ("M10 10 C1 2 3 4 5 L60 10", ["M", [10, 10]]),
        ("M10 10 A5 5 0 0 1", ["M", [10, 10]]),
        ("M10 10 L x L20 20", ["M", [10, 10]]),
        ("M10 10 H Z", ["M", [10, 10]]),
        ("M10 10 Z 20 20 L30 30", ["M", [10, 10], "Z", []]),
    ],
)
def test_path_is_read_up_to_a_command_that_lacks_numbers(path, expected):
    assert utils.normalise_svg_path(path) == expected


@pytest.mark.parametrize("path", ["M10", "M10 10 L60 10 L60", "M10 10 Z 20"])
def test_incomplete_path_does_not_stop_the_conversion(path):
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        f'<path d="{path}"/><rect width="5" height="5"/></svg>'
    )
    drawing = svglib.svg2rlg(io.BytesIO(svg.encode()))
    renderPDF.drawToString(drawing)


def _clippings(drawing):
    return [n for n in _walk(drawing) if isinstance(n, ClippingPath)]


def test_clip_path_is_built_once_for_all_references(monkeypatch):
    # Building the clipping path of a <clipPath> again for every element that
    # refers to it made the cost grow with the number of references
    calls = []
    original = svglib.Svg2RlgShapeConverter.convertShape

    def counting(self, name, node, clipping=None):
        if node.getparent() is not None and node.getparent().tag.endswith("clipPath"):
            calls.append(name)
        return original(self, name, node, clipping)

    monkeypatch.setattr(svglib.Svg2RlgShapeConverter, "convertShape", counting)

    def clippings(references):
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
            '<defs><clipPath id="c"><rect width="5" height="5"/>'
            '<circle cx="9" cy="9" r="3"/></clipPath></defs>'
            + '<rect width="9" height="9" clip-path="url(#c)"/>' * references
            + "</svg>"
        )
        calls.clear()
        return _clippings(drawing_from_svg(svg))

    clippings(1)
    calls_for_one = len(calls)
    clips = clippings(20)
    assert len(calls) == calls_for_one
    assert len(clips) == 20
    # Each element gets its own clipping path, which shares the points
    assert len({id(c) for c in clips}) == 20
    assert len({id(c.points) for c in clips}) == 1
    assert all(c.points == clips[0].points for c in clips)


def test_clip_path_with_many_shapes_is_combined_in_linear_time():
    # The shapes were combined by rebuilding the lists, which is quadratic: 8000
    # shapes took about a minute. The time of four times the shapes is compared,
    # as an absolute limit depends on the speed of the machine: it is about four
    # times as long when the cost is linear, and sixteen times when quadratic.
    import time

    def convert(count):
        shapes = '<rect width="1" height="1"/>' * count
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            f'<defs><clipPath id="c">{shapes}</clipPath></defs>'
            '<rect width="9" height="9" clip-path="url(#c)"/></svg>'
        )
        start = time.process_time()
        clips = _clippings(drawing_from_svg(svg))
        elapsed = time.process_time() - start
        assert len(clips) == 1
        assert len(clips[0].operators) == count * 5
        return elapsed

    small = min(convert(2000) for _ in range(2))
    large = convert(8000)
    assert large < 8 * small


def test_empty_clip_path_is_cached_and_still_clips_everything():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<defs><clipPath id="c"><rect width="-5" height="5"/></clipPath></defs>'
        + '<rect width="9" height="9" clip-path="url(#c)"/>' * 3
        + "</svg>"
    )
    clips = _clippings(drawing_from_svg(svg))
    assert len(clips) == 3
    assert all(len(c.points) == 2 for c in clips)


def _path_operators(d):
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        f'<path d="{d}" fill="red"/></svg>'
    )
    drawing = drawing_from_svg(svg)
    group = drawing.contents[0].contents[0]
    return [shape.operators for shape in group.contents]


def test_unclosed_subpaths_are_closed_for_the_fill_copy():
    # moveTo = 0, lineTo = 1, closePath = 3; a path that is already closed is kept
    closed, original = _path_operators("M0 0 L1 1 M2 2 L3 3 Z M4 4 L5 5")
    assert closed == [0, 1, 3, 0, 1, 3, 0, 1, 3]
    assert original == [0, 1, 0, 1, 3, 0, 1]


def test_many_subpaths_are_closed_in_linear_time():
    def convert(count):
        start = time.process_time()
        closed, _ = _path_operators("M0 0" + "m1 1" * count)
        elapsed = time.process_time() - start
        assert closed.count(3) == count + 1
        return elapsed

    small = min(convert(16000) for _ in range(2))
    large = convert(64000)
    assert large < 8 * small
