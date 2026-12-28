"""The <use> element: references, cycles and expansion limits."""

import logging
from typing import Any

import pytest
from lxml import etree
from reportlab.graphics.shapes import (
    Group,
    Path,
    Rect,
)
from reportlab.lib import colors

from svglib import svglib
from tests.utils import (
    drawing_from_svg,
)


class TestUseNode:
    def test_use(self, drawing_source=None):
        drawing = drawing_from_svg(
            drawing_source
            or """
            <?xml version="1.0"?>
            <svg version="1.1"
                 xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="10cm" height="3cm" viewBox="0 0 100 30">
              <defs>
                  <rect id="MyRect" width="60" height="10"/>
              </defs>
              <rect x=".1" y=".1" width="99.8" height="29.8"
                    fill="none" stroke="blue" stroke-width=".2" />
              <use x="20" y="10" xlink:href="#MyRect" />
              <use x="30" y="20" xlink:href="#MyRect" fill="#f00" />
            </svg>
        """
        )
        main_group = drawing.contents[0]
        # First Rect
        assert isinstance(main_group.contents[0], Rect)
        # Second Rect defined by the use node (inside a Group)
        assert isinstance(main_group.contents[1].contents[0], Rect)
        assert main_group.contents[1].contents[0].fillColor == colors.black  # default
        # Attributes on the use node are applied to the referenced content
        assert isinstance(main_group.contents[2].contents[0], Rect)
        assert main_group.contents[2].contents[0].fillColor == colors.red

    def test_use_href_svg2(self):
        """In SVG 2, xlink:href="" can be simply href=""."""
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg"
                 width="10cm" height="3cm" viewBox="0 0 100 30">
              <defs>
                <rect id="MyRect" x=".1" y=".1" width="99.8" height="29.8"
                      fill="none" stroke="blue" />
              </defs>
              <use x="20" y="10" href="#MyRect" />
            </svg>
        """
        )
        assert isinstance(drawing.contents[0].contents[0].contents[0], Rect)

    def test_use_position_lengths(self):
        """The x and y of a <use> are lengths, so they can have a unit."""
        drawing = drawing_from_svg(
            """
            <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
              <defs>
                <rect id="MyRect" width="10" height="10"/>
              </defs>
              <use href="#MyRect" x="20px" y="1in"/>
              <use href="#MyRect" x="50%" y="10%"/>
              <g font-size="10"><use href="#MyRect" x="2em"/></g>
            </svg>
        """
        )
        main_group = drawing.contents[0]
        assert main_group.contents[0].transform == (1, 0, 0, 1, 20, 96)
        assert main_group.contents[1].transform == (1, 0, 0, 1, 100, 10)
        assert main_group.contents[2].contents[0].transform == (1, 0, 0, 1, 20, 0)

    def test_use_with_defs_at_end(self):
        self.test_use(
            drawing_source="""
            <?xml version="1.0"?>
            <svg version="1.1"
                 xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="10cm" height="3cm" viewBox="0 0 100 30">
              <rect x=".1" y=".1" width="99.8" height="29.8"
                    fill="none" stroke="blue" stroke-width=".2" />
              <use x="20" y="10" xlink:href="#MyRect" />
              <use x="30" y="20" xlink:href="#MyRect" fill="#f00" />
              <defs>
                  <rect id="MyRect" width="60" height="10"/>
              </defs>
            </svg>
        """
        )

    def test_transform_inherited_by_use(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="900" height="600">
                <g id="c">
                    <path id="t" d="M 0,-100 V 0 H 50"
                          transform="rotate(18 0,-100)"/>
                    <use xlink:href="#t" transform="scale(-1,1)"/>
                </g>
            </svg>
        """
        )
        cgroup_node = drawing.contents[0].contents[0]
        assert (
            cgroup_node.contents[0].transform
            == cgroup_node.contents[1].contents[0].transform
        ), (
            "The transform of the original path is different from the transform of "
            "the reused path."
        )

    def test_use_forward_reference(self):
        """
        Sometimes, a node definition pointed to by xlink:href can appear after
        it has been referenced. But the order should remain.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="900" height="600">
                <use xlink:href="#back" x="-100"/>
                <rect id="back" x="42" y="42" width="416" height="216" fill="#007a5e"/>
            </svg>
        """
        )
        assert len(drawing.contents[0].contents) == 2
        assert isinstance(drawing.contents[0].contents[0], Group)
        assert isinstance(drawing.contents[0].contents[1], Rect)

    def test_use_nested_expansion_is_bounded(self, caplog):
        """
        Nested <use> elements referencing groups of <use> elements multiply
        and must not expand without limit.
        """
        levels = ['<rect id="l0" width="1" height="1"/>']
        for i in range(1, 6):
            levels.append(
                f'<g id="l{i}">' + f'<use xlink:href="#l{i - 1}"/>' * 10 + "</g>"
            )
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
                f'<defs>{"".join(levels)}</defs><use xlink:href="#l5"/></svg>'
            )
        assert drawing is not None
        limit_hits = [r for r in caplog.records if "Too many <use>" in r.message]
        assert len(limit_hits) == 1

    @staticmethod
    def _count_rects(shape: Any) -> int:
        return sum(
            1 if isinstance(child, Rect) else TestUseNode._count_rects(child)
            for child in getattr(shape, "contents", [])
        )

    def test_use_expansion_of_large_groups_is_bounded(self, caplog, monkeypatch):
        """
        The number of <use> expansions is not the only cost: each one copies and
        renders its whole target, so a big leaf group must not be expanded
        thousands of times either (GHSA-xpfm-fw4h-qxwv).
        """
        # A small budget keeps this fast. Without a limit on cloned elements the
        # same document clones about 450,000 rects, which takes minutes and
        # gigabytes. The cost is in the <defs>, so the drawing can't show it:
        # the budget running out is the result to check.
        monkeypatch.setattr(svglib, "MAX_USE_CLONED_ELEMENTS", 2_000, raising=False)
        levels = ['<g id="l0">' + '<rect width="1" height="1"/>' * 50 + "</g>"]
        for i in range(1, 5):
            levels.append(
                f'<g id="l{i}">' + f'<use xlink:href="#l{i - 1}"/>' * 10 + "</g>"
            )
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
                f'<defs>{"".join(levels)}</defs><use xlink:href="#l4"/></svg>'
            )
        assert drawing is not None
        hits = [r for r in caplog.records if "cloned elements" in r.message]
        assert len(hits) == 1

    def test_use_cloned_elements_budget(self, caplog, monkeypatch):
        """Each expansion is charged the size of its target, then <use> stops."""
        monkeypatch.setattr(svglib, "MAX_USE_CLONED_ELEMENTS", 100)
        # 31 elements per clone (the group and 30 rects): three fit in 100.
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
                '<defs><g id="g">'
                + '<rect width="1" height="1"/>' * 30
                + "</g></defs>"
                + '<use xlink:href="#g"/>' * 10
                + "</svg>"
            )
        assert self._count_rects(drawing) == 90
        hits = [r for r in caplog.records if "cloned elements" in r.message]
        assert len(hits) == 1

    def test_use_cloned_budget_counts_the_size_of_attributes(self, caplog, monkeypatch):
        """A long attribute costs 1 for every 100 characters, so big targets run out."""
        monkeypatch.setattr(svglib, "MAX_USE_CLONED_ELEMENTS", 500)
        # The path costs 1 + (10,000 + 12) // 100 = 101: four fit in 500.
        d = "M0 0 " + "L1 1 " * 2000
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
                f'<defs><path id="p" fill="none" d="{d}"/></defs>'
                + '<use xlink:href="#p"/>' * 10
                + "</svg>"
            )
        assert self._count_paths(drawing) == 4
        hits = [r for r in caplog.records if "cloned elements" in r.message]
        assert len(hits) == 1

    def test_use_clone_cost_of_small_elements_is_one_each(self):
        root = etree.fromstring(
            '<g><rect width="1" height="1"/><text>' + "x" * 250 + "</text></g>"
        )
        # g, rect, and a text of 250 characters (1 + 2)
        assert svglib._clone_cost(root) == 1 + 1 + 3

    def test_use_clone_cost_counts_text_after_a_child_like_text_in_it(self):
        """Text after a child element is its tail, and a clone copies it as well."""
        text = "x" * 1000
        inside = etree.fromstring("<g>" + text + "<desc/></g>")
        after = etree.fromstring("<g><desc/>" + text + "</g>")
        assert svglib._clone_cost(after) == svglib._clone_cost(inside) == 2 + 10

    def test_use_of_an_element_with_long_tail_text_is_limited(self, monkeypatch):
        monkeypatch.setattr(svglib, "MAX_USE_CLONED_ELEMENTS", 50)
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
            '<defs><g id="t"><path d="M0 0h1"/>'
            + "A" * 1000
            + "</g></defs>"
            + '<use xlink:href="#t"/>' * 40
            + "</svg>"
        )
        # each clone costs 1 for the g and 1 + 10 for the path, so four fit in 50
        # (a drawn path is two Path shapes: its fill and its stroke)
        assert self._count_paths(drawing) == 4 * 2

    @staticmethod
    def _count_paths(shape: Any) -> int:
        return sum(
            1 if isinstance(child, Path) else TestUseNode._count_paths(child)
            for child in getattr(shape, "contents", [])
        )

    def test_use_self_reference_is_skipped(self, caplog):
        """
        A <use> pointing at itself must be skipped, not recurse forever.
        """
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
                '<use id="a" xlink:href="#a"/></svg>'
            )
        assert drawing is not None
        assert any("Circular <use>" in r.message for r in caplog.records)

    def test_use_cycle_is_skipped(self, caplog):
        """
        Cycles of two and three elements, each pointing at the next through
        a <use>, must be skipped, not recurse forever.
        """
        cycles = {
            "two": (
                '<g id="a"><use xlink:href="#b"/></g>'
                '<g id="b"><use xlink:href="#a"/></g>'
            ),
            "three": (
                '<g id="a"><use xlink:href="#b"/></g>'
                '<g id="b"><use xlink:href="#c"/></g>'
                '<g id="c"><use xlink:href="#a"/></g>'
            ),
        }
        for name, defs in cycles.items():
            caplog.clear()
            with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
                drawing = drawing_from_svg(
                    '<svg xmlns="http://www.w3.org/2000/svg" '
                    'xmlns:xlink="http://www.w3.org/1999/xlink" '
                    f'width="10" height="10"><defs>{defs}</defs>'
                    '<use xlink:href="#a"/></svg>'
                )
            assert drawing is not None, name
            assert any("Circular <use>" in r.message for r in caplog.records), name

    def test_use_cycle_through_nested_group_is_skipped(self, caplog):
        """
        Rendering a clone of #c rebinds #a to the cloned element; the cycle
        must still be detected.
        """
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
                '<defs><g id="c"><g id="a"><use href="#c"/><use href="#a"/></g></g>'
                '</defs><use href="#a"/></svg>'
            )
        assert drawing is not None
        assert any("Circular <use>" in r.message for r in caplog.records)

    def test_use_repeated_reference_is_not_a_cycle(self, caplog):
        """
        Reusing the same definition many times, also nested, is legitimate
        and must not be reported as a cycle.
        """
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                '<svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
                '<defs><rect id="r" width="1" height="1"/>'
                '<g id="g"><use xlink:href="#r"/><use xlink:href="#r"/></g></defs>'
                '<use xlink:href="#g"/><use xlink:href="#g"/></svg>'
            )
        assert drawing is not None
        assert not caplog.records

    def test_use_node_properties(self):
        """
        Properties on the use node apply to the referenced item.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg version="1.1"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="900" height="600">
                <path id="a" fill="#FF0000" d="M-15 37.57h60L-15 0v80h60l-60-60z"/>
                <use stroke="#003893" stroke-width="5" xlink:href="#a"/>
                <use stroke="#003893" stroke-width="2" xlink:href="#a"/>
            </svg>
        """
        )
        use_path1 = drawing.contents[0].contents[1].contents[0].contents[0]
        use_path2 = drawing.contents[0].contents[2].contents[0].contents[0]
        # Attribute from <path> node
        assert use_path1.fillColor == colors.Color(1, 0, 0, 1)
        # Attribute from <use> node
        assert use_path1.strokeWidth == 5
        assert use_path2.strokeWidth == 2

    def test_use_node_with_unclosed_path(self):
        """
        When a <use> node references an unclosed path (which is a group with two
        different paths for filling and stroking), the use properties shouldn't
        affect the no-stroke property of the fake stroke-only path.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="900" height="600" viewBox="0 0 9 6">
                <defs>
                    <path d="M0,0 4.5,3 0,6" id="X"/>
                </defs>
                <use xlink:href="#X" fill="#f00" stroke="#ffb612" stroke-width="2"/>
            </svg>
        """
        )
        use_group = drawing.contents[0].contents[0].contents[0]
        assert use_group.contents[0].getProperties()["strokeWidth"] == 0
        assert use_group.contents[0].getProperties()["strokeColor"] is None


class TestImageReferences:
    """An <image> that refers to a fragment of the document is limited as a <use>."""

    HEAD = (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="100">'
    )

    def test_image_cycle_is_skipped(self, caplog):
        """
        An <image> that refers to a group or <svg> that contains it must be
        skipped, not recurse until RecursionError.
        """
        cycles = {
            "nested-svg": (
                '<svg id="inner" width="50" height="50">'
                '<image xlink:href="#inner" width="50" height="50"/></svg>'
                '<image xlink:href="#inner" width="50" height="50"/>'
            ),
            "two": (
                '<g id="a"><image href="#b"/></g><g id="b"><image href="#a"/></g>'
                '<image href="#a"/>'
            ),
        }
        for name, content in cycles.items():
            caplog.clear()
            with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
                drawing = drawing_from_svg(f"{self.HEAD}{content}</svg>")
            assert drawing is not None, name
            assert any("Circular" in r.message for r in caplog.records), name

    def test_image_referring_to_itself_is_skipped(self):
        """
        An <image> that refers to its own id is not defined yet at that point:
        it was an AttributeError, and is skipped now, as any forward reference.
        """
        drawing = drawing_from_svg(f'{self.HEAD}<image id="a" href="#a"/></svg>')
        assert drawing is not None

    def test_image_nested_expansion_is_bounded(self, caplog):
        """
        Groups of two <image> elements, each referring to the group before it,
        double with every level: 22 levels are about 4 million expansions from
        a 2 KB file, which took hours, and must stop at the budget.
        """
        levels = ['<g id="g0"><rect width="1" height="1"/></g>']
        for i in range(1, 23):
            levels.append(
                f'<g id="g{i}"><image href="#g{i - 1}"/><image href="#g{i - 1}"/></g>'
            )
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                f'{self.HEAD}<defs>{"".join(levels)}</defs><image href="#g22"/></svg>'
            )
        assert drawing is not None
        limit_hits = [r for r in caplog.records if "Too many <use>" in r.message]
        assert len(limit_hits) == 1

    def test_image_repeated_reference_is_not_a_cycle(self, caplog):
        """
        Referring to the same fragment many times, also nested, is legitimate
        and must be rendered every time, not reported as a cycle.
        """
        with caplog.at_level(logging.ERROR, logger="svglib.svglib"):
            drawing = drawing_from_svg(
                f'{self.HEAD}<defs><g id="r"><rect width="1" height="1"/></g>'
                '<g id="g"><image href="#r"/><image href="#r"/></g></defs>'
                '<image href="#g"/><image href="#g"/></svg>'
            )
        assert drawing is not None
        assert not caplog.records
        assert TestUseNode._count_rects(drawing) == 4


class TestUseOfSvg:
    """A <use> that refers to an <svg>."""

    def _bounds(self, svg_attrs, uses):
        return drawing_from_svg(
            f"""<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
            <defs><svg id="s" {svg_attrs}><rect width="100%" height="100%"/></svg>
            </defs>{uses}</svg>"""
        ).getBounds()

    @pytest.mark.parametrize(
        "svg_attrs, use, size",
        [
            ("", 'width="40" height="30"', (40, 30)),
            ('width="20" height="20"', 'width="60" height="60"', (60, 60)),
            ('width="20" height="20"', "", (20, 20)),
            ('width="20" height="20"', 'width="auto" height="auto"', (20, 20)),
            ("", 'width="50%" height="25%"', (50, 25)),
            ("", 'style="width: 40px; height: 40px"', (40, 40)),
        ],
    )
    def test_size_of_the_use_replaces_the_size_of_the_svg(self, svg_attrs, use, size):
        x0, y0, x1, y1 = self._bounds(
            f'viewBox="0 0 10 10" preserveAspectRatio="none" {svg_attrs}',
            f'<use href="#s" {use}/>',
        )

        # The drawing is in points, 0.75 of a user unit
        assert (x1 - x0, y1 - y0) == pytest.approx((size[0] * 0.75, size[1] * 0.75))

    def test_size_of_one_use_is_not_kept_for_the_next(self):
        x0, y0, x1, y1 = self._bounds(
            'viewBox="0 0 10 10" width="20" height="20"',
            '<use href="#s" width="50" height="50"/><use href="#s" x="60" y="60"/>',
        )

        assert (x1, y1 - y0) == pytest.approx((80 * 0.75, 80 * 0.75))


@pytest.mark.parametrize(
    "link, width",
    [
        ('href="#small" xlink:href="#big"', 20),
        ('xlink:href="#big" href="#small"', 20),
        ('xlink:href="#big"', 60),
        ('href="#small" xlink:href="#missing"', 20),
    ],
)
def test_href_wins_over_xlink_href(link, width):
    drawing = drawing_from_svg(
        f"""<svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="100">
          <defs>
            <rect id="small" width="20" height="20"/>
            <rect id="big" width="60" height="60"/>
          </defs>
          <use {link}/>
        </svg>"""
    )
    # the size of the drawing is in points, 0.75 of the user units
    left, _, right, _ = drawing.getBounds()
    assert right - left == width * 0.75


def _clip_boxes(shape):
    """The bounds of every clipping path in a drawing, but not of one with no points."""
    found = []
    if isinstance(shape, svglib.ClippingPath) and shape.points:
        found.append(shape.getBounds())
    for child in getattr(shape, "contents", []):
        found.extend(_clip_boxes(child))
    return found


def _use_symbol(
    symbol_attrs, content, use_attrs='width="40" height="40" x="10" y="10"'
):
    return drawing_from_svg(
        f"""
        <svg xmlns="http://www.w3.org/2000/svg"
             xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="100">
          <defs><symbol id="s" {symbol_attrs}>{content}</symbol></defs>
          <use xlink:href="#s" {use_attrs}/>
        </svg>
        """
    )


class TestSymbolViewport:
    def test_content_outside_the_viewport_is_clipped(self):
        drawing = _use_symbol(
            'viewBox="0 0 10 10"', '<rect width="20" height="20" fill="red"/>'
        )
        assert _clip_boxes(drawing) == [(0, 0, 40, 40)]

    @pytest.mark.parametrize("overflow", ["visible", "auto", " VISIBLE "])
    def test_overflow_visible_is_not_clipped(self, overflow):
        drawing = _use_symbol(
            f'viewBox="0 0 10 10" overflow="{overflow}"',
            '<rect width="20" height="20" fill="red"/>',
        )
        assert _clip_boxes(drawing) == []

    def test_content_inside_the_viewport_is_left_as_it_is(self):
        drawing = _use_symbol(
            'viewBox="0 0 10 10"', '<rect width="10" height="10" fill="red"/>'
        )
        assert _clip_boxes(drawing) == []

    def test_empty_symbol_has_nothing_to_clip(self):
        drawing = _use_symbol('viewBox="0 0 10 10"', "")
        assert _clip_boxes(drawing) == []

    def test_clip_path_without_points_has_no_bounds_to_clip(self):
        drawing = _use_symbol(
            'viewBox="0 0 10 10"',
            '<clipPath id="c"><path d="M10"/></clipPath>'
            '<rect width="20" height="20" fill="red" clip-path="url(#c)"/>',
        )
        assert _clip_boxes(drawing) == []

    @pytest.mark.parametrize(
        "symbol_size, use_size, viewport",
        [
            ('width="30" height="20"', "", (0, 0, 30, 20)),
            ('width="30" height="20"', 'width="40" height="40"', (0, 0, 40, 40)),
            ('width="30" height="20"', 'height="40"', (0, 0, 30, 40)),
            ('width="30" height="20"', 'width="auto" height="auto"', (0, 0, 30, 20)),
            ('width="50%"', 'height="40"', (0, 0, 50, 40)),
            ("", "", (0, 0, 100, 100)),
        ],
    )
    def test_size_of_the_symbol_is_the_default_size_of_the_use(
        self, symbol_size, use_size, viewport
    ):
        """SVG 2: the width and height of a <symbol> are those of a <use> without."""
        drawing = _use_symbol(
            f'viewBox="0 0 10 10" {symbol_size}',
            '<rect width="200" height="200" fill="red"/>',
            use_attrs=f'x="10" y="10" {use_size}',
        )
        assert _clip_boxes(drawing) == [viewport]

    def test_slice_is_clipped_to_the_viewport(self):
        drawing = _use_symbol(
            'viewBox="0 0 20 10" preserveAspectRatio="xMidYMid slice"',
            '<rect width="20" height="10" fill="red"/>',
        )
        assert _clip_boxes(drawing) == [(0, 0, 40, 40)]
