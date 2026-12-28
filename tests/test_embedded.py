"""Embedded and referenced images and SVGs."""

import base64
from io import BytesIO

import pytest
from PIL import EpsImagePlugin
from PIL import Image as PILImage
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import Group

from svglib import svglib as svglib_module
from svglib.svglib import FILE_IMAGE_FORMATS, ClippingPath, svg2rlg
from tests.utils import (
    drawing_from_svg,
    find_image_in_drawing,
)


class TestEmbedded:
    def test_svg_in_svg(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" version="1.1"
                 viewBox="0 0 210 297" height="297mm" width="210mm">
              <g>
                <rect ry="5" y="15" x="11" height="85" width="90"
                   style="fill:#b8393d;stroke:#dfd8c3;stroke-width:0.75;" />
                <text id="text8866" y="32" x="25"
                   style="font-size:10px;line-height:1.25;font-family:sans-serif;">
                   <tspan x="25" y="31" style="stroke-width:0.2">Test 1,2,3</tspan>
                </text>
              </g>
              <g>
              <svg xmlns="http://www.w3.org/2000/svg" version="1.1"
                 viewBox="0 0 210 50" x="0" y="100" height="25mm" width="105mm">
                <g>
                  <text y="30" x="5"
                   style="line-height:1.25;font-family:sans-serif;">
                   <tspan x="5" y="30"
                     style="font-size:25px;stroke-width:0.2">TEST</tspan></text>
                </g>
              </svg>
              </g>
            </svg>
        """
        )
        embedded_svg_group = drawing.contents[0].contents[1].contents[0]
        # x / y translation
        assert embedded_svg_group.getProperties()["transform"][-2:] == pytest.approx(
            (0, 100)
        )
        # viewBox scaling: 105mm is 396.85 user units of the parent, for 210
        # user units of the nested viewBox
        assert (
            pytest.approx(1.89, 0.001)
            == embedded_svg_group.getProperties()["transform"][0]
        )
        assert (
            pytest.approx(1.89, 0.001)
            == embedded_svg_group.getProperties()["transform"][3]
        )

    @pytest.mark.parametrize(
        "image_attributes",
        [
            'width="40" height="20" preserveAspectRatio="none"',
            'width="40" height="20"',
            'width="40" height="20" preserveAspectRatio="xMinYMax slice"',
        ],
    )
    def test_svg_in_image_fills_the_image_viewport(self, tmp_path, image_attributes):
        """An <image> of an SVG document draws it in the image's viewport, with
        the image's preserveAspectRatio, like a nested <svg> (issue #237)."""
        (tmp_path / "square.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200mm" height="200mm"'
            ' viewBox="0 0 10 10" preserveAspectRatio="xMaxYMin meet">'
            '<rect width="10" height="10"/></svg>'
        )
        header = (
            '<svg xmlns="http://www.w3.org/2000/svg"'
            ' xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="100">'
        )
        image = tmp_path / "image.svg"
        image.write_text(
            header + f'<image xlink:href="square.svg" x="5" y="5" {image_attributes}/>'
            # The same document again, at another size
            '<image xlink:href="square.svg" x="60" y="60" width="10" height="10"/>'
            "</svg>"
        )
        inline = tmp_path / "inline.svg"
        nested = '<rect width="10" height="10"/></svg>'
        inline.write_text(
            header
            + f'<svg x="5" y="5" viewBox="0 0 10 10" {image_attributes}>{nested}'
            + f'<svg x="60" y="60" width="10" height="10" viewBox="0 0 10 10">{nested}'
            + "</svg>"
        )
        image_groups = svg2rlg(str(image)).contents[0].contents
        inline_groups = svg2rlg(str(inline)).contents[0].contents
        assert len(image_groups) == len(inline_groups) == 2
        for image_group, inline_group in zip(image_groups, inline_groups):
            assert image_group.getBounds() == pytest.approx(inline_group.getBounds())

    def test_embedded_svg_with_percentages(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" version="1.1" height="100"
                 width="100">
                <rect height="100%" width="100%" x="0" y="0" />
                <svg height="15" width="15" x="45" y="45">
                    <rect fill="black" height="100%" width="100%" x="0" y="0" />
                </svg>
            </svg>
        """
        )
        inner_rect = drawing.contents[0].contents[1].contents[0]
        assert inner_rect.width == 15

    def test_nested_svg_without_width_height(self):
        """A nested <svg viewBox="..."> with omitted width/height should
        default to 100% of the parent viewport (SVG 1.1 §5.1.2). Without
        the fallback, the viewBox-to-viewport scaling was skipped and
        inner content rendered at viewBox-unit size instead of filling
        the slot."""
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" version="1.1"
                 width="200" height="200">
              <svg viewBox="0 0 50 50">
                <rect x="0" y="0" width="50" height="50"/>
              </svg>
            </svg>
        """
        )
        # Measured in the drawing, after the parent's scaling
        xmin, ymin, xmax, ymax = drawing.contents[0].getBounds()
        # Parent viewport is 200x200px = 150x150pt (px→pt at 0.75). The inner
        # SVG inherits the parent slot, so the rect fills 150×150pt — not
        # 50×50 (viewBox units without scaling), which is what happens without
        # the fallback.
        assert xmax - xmin == pytest.approx(150)
        assert ymax - ymin == pytest.approx(150)

    @pytest.mark.parametrize(
        "outer",
        [
            'width="400" height="400"',
            'width="400" height="400" viewBox="0 0 400 400"',
            'width="210mm" height="297mm" viewBox="0 0 210 297"',
        ],
    )
    def test_nested_svg_fills_its_viewport(self, outer):
        """The content of a nested <svg> fills the rectangle given by its x, y,
        width and height, in the user units of the parent."""
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg" {outer}>
              <rect x="50" y="50" width="70" height="70"/>
              <svg x="50" y="50" width="70" height="70" viewBox="0 0 200 200">
                <rect x="0" y="0" width="200" height="200"/>
              </svg>
            </svg>
        """
        )
        main_group = drawing.contents[0]

        def bounds_in_drawing(shape):
            return Group(shape, transform=main_group.transform).getBounds()

        reference, nested = main_group.contents
        assert bounds_in_drawing(nested) == pytest.approx(bounds_in_drawing(reference))

    def test_old_inkscape_warning(self, caplog):
        """SVGs from Inkscape <0.92 (90 dpi) should log a warning; newer should not."""
        old_svg = """<?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
                 inkscape:version="0.91 r13725"
                 width="100" height="100">
              <rect width="100" height="100"/>
            </svg>"""
        new_svg = """<?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
                 inkscape:version="0.92.4 (5da689c313, 2019-01-14)"
                 width="100" height="100">
              <rect width="100" height="100"/>
            </svg>"""
        plain_svg = """<?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
              <rect width="100" height="100"/>
            </svg>"""
        import logging

        with caplog.at_level(logging.WARNING, logger="svglib.svglib"):
            drawing_from_svg(old_svg)
        assert any("pre-0.92" in r.message for r in caplog.records)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="svglib.svglib"):
            drawing_from_svg(new_svg)
        assert not caplog.records

        with caplog.at_level(logging.WARNING, logger="svglib.svglib"):
            drawing_from_svg(plain_svg)
        assert not caplog.records

    def test_png_in_svg_file_like(self):
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg" version="1.1"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 viewBox="0 0 210 297" height="297mm" width="210mm">
              <image id="refImage" xlink:href="../png/jpeg-required-201-t.png"
                     height="36" width="48" y="77" x="50" />
            </svg>
        """
        )
        # FIXME: test the error log when we can require pytest >= 3.4
        # No image as relative path in file-like input cannot be determined.
        assert drawing.contents[0].contents == []

    def test_image_size_fallback_no_size(self):
        # The embedded image is a 5px x 5px red square.
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 viewBox="0,0,5,5" width="5" height="5" version="1.1">

                <image id="image-1" xlink:href="data:image/png;base64,iVBORw0KGgoAAAANS
                UhEUgAAAAUAAAAFCAYAAACNbyblAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAGXRFWHRTb2Z0
                d2FyZQB3d3cuaW5rc2NhcGUub3Jnm+48GgAAABVJREFUCJlj/M/A8J8BDTChC1BBEADOqQI
                IH8PejQAAAABJRU5ErkJggg=="/>
            </svg>
        """
        )

        image = find_image_in_drawing(drawing)

        assert image is not None
        assert image.width == 5
        assert image.height == 5

    def test_image_size_fallback_only_width(self):
        """
        The image size aspect ratio should be preserved. The image is 5px x 10px
        and a width of 3px should scale the height to 6px.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 viewBox="0,0,5,5" width="5" height="5" version="1.1">

                <image xlink:href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUAAA
                AKCAYAAAB8OZQwAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAGXRFWHRTb2Z0d2FyZQB3d3cua
                W5rc2NhcGUub3Jnm+48GgAAABVJREFUCJlj/M/A8J8BDTChCwwlQQCmdgISIETfOwAAAABJ
                RU5ErkJggg==" width="3"/>
            </svg>
        """
        )

        image = find_image_in_drawing(drawing)

        assert image is not None
        assert image.width == 3
        assert image.height == 6

    @pytest.mark.parametrize(
        "data",
        [
            "AAAA",  # valid base64, but not an image
            "!!!",  # not base64
            "iVBORw0KGgoAAAANSUhEUgAAAAUAAAAKCAYAAAB8OZQw",  # truncated PNG
            "\u00e9",  # not ASCII
        ],
    )
    def test_invalid_image_data_is_ignored(self, data):
        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="5" height="5">
                <rect width="5" height="5" fill="red"/>
                <image xlink:href="data:image/png;base64,{data}" width="3"/>
            </svg>
        """
        )

        assert find_image_in_drawing(drawing) is None
        assert drawing.contents[0].contents[0].fillColor is not None

    @pytest.mark.parametrize("mode", ["RGB", "RGBA", "P"])
    @pytest.mark.parametrize("damage", ["cut in half", "garbage IDAT", "huge"])
    def test_damaged_png_is_ignored(self, mode, damage, monkeypatch):
        buffer = BytesIO()
        PILImage.effect_noise((32, 32), 64).convert(mode).save(buffer, "PNG")
        data = buffer.getvalue()
        if damage == "cut in half":
            data = data[: len(data) // 2]
        elif damage == "garbage IDAT":
            start = data.index(b"IDAT") + 4
            data = data[:start] + b"\xff" * 20 + data[start + 20 :]
        else:
            monkeypatch.setattr(PILImage, "MAX_IMAGE_PIXELS", 100)
        encoded = base64.b64encode(data).decode("ascii")

        drawing = drawing_from_svg(
            f"""
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="5" height="5">
                <image xlink:href="data:image/png;base64,{encoded}" width="3"/>
            </svg>
        """
        )

        assert find_image_in_drawing(drawing) is None
        assert renderPDF.drawToString(drawing).startswith(b"%PDF")

    def test_image_size_fallback_only_height(self):
        """
        The image size aspect ratio should be preserved. The image is 5px x 10px
        and a height of 8px should scale the width to 4px.
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 viewBox="0,0,5,5" width="5" height="5" version="1.1">

                <image xlink:href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUAAA
                AKCAYAAAB8OZQwAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAGXRFWHRTb2Z0d2FyZQB3d3cua
                W5rc2NhcGUub3Jnm+48GgAAABVJREFUCJlj/M/A8J8BDTChCwwlQQCmdgISIETfOwAAAABJ
                RU5ErkJggg==" height="8"/>
            </svg>
        """
        )

        image = find_image_in_drawing(drawing)

        assert image is not None
        assert image.width == 4
        assert image.height == 8

    def test_image_with_transform(self):
        """
        This test will ensure that the image transform is correctly applied
        to the image in a single group.
        """
        drawing = drawing_from_svg("""
        <svg version="1.1" viewBox="0 0 50 50" width="50" height="50"
            xmlns:xlink="http://www.w3.org/1999/xlink"
            xmlns="http://www.w3.org/2000/svg"
            xmlns:svg="http://www.w3.org/2000/svg">
            <image x="0" y="0" width="100" height="100" transform="scale(0.5, 0.5)"
            xlink:href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAGQAAABkCAYAAA
            Bw4pVUAAAACXBIWXMAAAfPAAAHzwGGUVlPAAAAGXRFWHRTb2Z0d2FyZQB3d3cuaW5rc2NhcG
            Uub3Jnm+48GgAAAQxJREFUeJzt3LENwEAIwEA+++/8qTNBLHQ3Acii5dyZOwucFVvMPH8PwJ
            cgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSI
            wgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSIwgMYLECBIjSM
            yZu+Oj3BYuJEaQGEFiBIkRJEaQGEFiBIkRJEaQGEFiBIkRJEaQGEFiBIkRJEaQGEFiBIkRJE
            aQGEFiBIkRJEaQGEFiBIkRJEaQGEFiBIkRJEaQGEFiBIkRJEaQGEFiBIkRJEaQGEFiBIkRJE
            aQGEFiBIkRJOYFi6UFwwW3DeAAAAAASUVORK5CYII="/>
        </svg>
        """)

        image_group = drawing.contents[0].contents[0]
        assert image_group.transform == (0.5, 0.0, 0.0, -0.5, 0.0, 100.0)

    def test_image_fractional_geometry_not_truncated(self):
        """Fractional <image> geometry must be preserved, not truncated to ints.

        A raster placed at fractional coordinates should land at the same
        position as a vector element with identical coordinates. Truncating
        x/y/width/height to whole points offset the raster by up to ~1pt and,
        because width/height were truncated too, the error grew across the
        image rather than being a constant shift (see issue #490).
        """
        drawing = drawing_from_svg(
            """
            <?xml version="1.0"?>
            <svg xmlns="http://www.w3.org/2000/svg"
                 xmlns:xlink="http://www.w3.org/1999/xlink"
                 width="100" height="100" version="1.1">

                <image x="10.7" y="20.7" width="50.7" height="50.7"
                    xlink:href="data:image/png;base64,iVBORw0KGgoAAAANS
                UhEUgAAAAUAAAAFCAYAAACNbyblAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAGXRFWHRTb2Z0
                d2FyZQB3d3cuaW5rc2NhcGUub3Jnm+48GgAAABVJREFUCJlj/M/A8J8BDTChC1BBEADOqQI
                IH8PejQAAAABJRU5ErkJggg=="/>
            </svg>
        """
        )

        image = find_image_in_drawing(drawing)

        assert image is not None
        assert image.x == 10.7
        assert image.width == 50.7
        assert image.height == 50.7
        # y is stored flipped as y + height; the enclosing group re-flips it.
        assert image.y == pytest.approx(20.7 + 50.7)


class TestDataUriImageFormats:
    """The decoder of an embedded data: image is not chosen from its bytes."""

    EPS = (
        b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 20 20\n%%EndComments\n"
        b"1 0 0 setrgbcolor 0 0 20 20 rectfill\nshowpage\n%%EOF\n"
    )

    @staticmethod
    def _svg(mime: str, data: bytes) -> str:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
            f'<image xlink:href="data:image/{mime};base64,'
            f'{base64.b64encode(data).decode()}" width="10" height="10"/></svg>'
        )

    @pytest.mark.parametrize("mime", ["png", "jpeg", "jpg"])
    def test_eps_is_not_decoded(self, mime, monkeypatch):
        """An EPS labeled as PNG or JPEG would run Ghostscript when rendered."""

        def fail(*args, **kwargs):
            raise AssertionError("Ghostscript must not be run")

        monkeypatch.setattr(EpsImagePlugin, "Ghostscript", fail)
        drawing = drawing_from_svg(self._svg(mime, self.EPS))
        assert find_image_in_drawing(drawing) is None

    @pytest.mark.parametrize(
        "mime, fmt, label",
        [
            ("png", "PNG", "png"),
            ("jpeg", "JPEG", "jpeg"),
            # The label is not checked against the bytes, as before.
            ("png", "JPEG", "jpeg-labeled-png"),
            ("jpeg", "PNG", "png-labeled-jpeg"),
        ],
    )
    def test_png_and_jpeg_are_decoded(self, mime, fmt, label):
        buffer = BytesIO()
        PILImage.new("RGB", (4, 4), (255, 0, 0)).save(buffer, fmt)
        drawing = drawing_from_svg(self._svg(mime, buffer.getvalue()))
        assert find_image_in_drawing(drawing) is not None, label


class TestImageFileSizeFallback:
    """An image file without a width or a height takes them from the file."""

    @staticmethod
    def _image(tmp_path, attributes: str):
        PILImage.new("RGB", (40, 20), (255, 0, 0)).save(tmp_path / "image.png")
        doc = tmp_path / "doc.svg"
        doc.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
            f'<image href="image.png" {attributes}/></svg>'
        )
        return find_image_in_drawing(svg2rlg(str(doc)))

    @pytest.mark.parametrize(
        "attributes, size",
        [
            ("", (40, 20)),
            ('width="100"', (100, 50)),
            ('height="10"', (20, 10)),
            ('width="30" height="30" preserveAspectRatio="none"', (30, 30)),
        ],
    )
    def test_size_of_the_file_is_used(self, tmp_path, attributes, size):
        image = self._image(tmp_path, attributes)
        assert (image.width, image.height) == size


class TestImagePreserveAspectRatio:
    """A raster image is fitted into its viewport as preserveAspectRatio says."""

    # A 2 x 1 PNG
    PNG = (
        "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAIAAAB7QOjdAAAAEElE"
        "QVR4nGP4z8DAwMDAAAAKAgH/1yQs+QAAAABJRU5ErkJggg=="
    )

    def _drawing(self, par: str):
        attribute = f' preserveAspectRatio="{par}"' if par is not None else ""
        return drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
            f'<image href="{self.PNG}" x="10" y="20" width="100" height="100"'
            f"{attribute}/></svg>"
        )

    @pytest.mark.parametrize(
        "par, box",
        [
            # x, top, width, height of the image in the viewport (10, 20, 100, 100)
            (None, (10, 45, 100, 50)),
            ("xMidYMid", (10, 45, 100, 50)),
            ("xMinYMin meet", (10, 20, 100, 50)),
            ("xMaxYMax", (10, 70, 100, 50)),
            ("none", (10, 20, 100, 100)),
            ("xMidYMid slice", (-40, 20, 200, 100)),
            ("xMinYMin slice", (10, 20, 200, 100)),
            ("xMaxYMax slice", (-90, 20, 200, 100)),
        ],
    )
    def test_image_is_fitted(self, par, box):
        image = find_image_in_drawing(self._drawing(par))
        x, top, width, height = box
        # y is stored flipped as y + height; the enclosing group re-flips it.
        assert (image.x, image.y, image.width, image.height) == pytest.approx(
            (x, top + height, width, height)
        )

    def test_slice_is_clipped_to_the_viewport(self):
        drawing = self._drawing("xMidYMid slice")
        clipped = drawing.contents[0].contents[0]
        clip = clipped.contents[0]
        assert isinstance(clip, ClippingPath)
        assert clip.getBounds() == (10, 20, 110, 120)

    def test_meet_is_not_clipped(self):
        drawing = self._drawing("xMidYMid meet")
        assert not any(
            isinstance(item, ClippingPath)
            for item in drawing.contents[0].contents[0].contents
        )

    @pytest.mark.parametrize(
        "par", ["foo", "xMinYMin  bogus", "foo slice", "xMinYMin slice x", "xminymin"]
    )
    def test_invalid_value_is_the_default(self, par):
        """An invalid preserveAspectRatio is ignored, as in browsers."""
        image = find_image_in_drawing(self._drawing(par))
        assert (image.x, image.y, image.width, image.height) == pytest.approx(
            (10, 45 + 50, 100, 50)
        )

    @pytest.mark.parametrize("par", ["xMidYMid meet", "xMidYMid slice"])
    def test_bounding_box_of_a_clip_path_is_the_viewport(self, par):
        drawing = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
            '<clipPath id="c" clipPathUnits="objectBoundingBox">'
            '<rect width="0.5" height="0.5"/></clipPath>'
            f'<image href="{self.PNG}" x="10" y="20" width="100" height="100" '
            f'preserveAspectRatio="{par}" clip-path="url(#c)"/></svg>'
        )
        clip = drawing.contents[0].contents[0].contents[0]
        assert isinstance(clip, ClippingPath)
        assert clip.getBounds() == pytest.approx((10, 20, 60, 70))

    def test_image_file_is_fitted(self, tmp_path):
        PILImage.new("RGB", (40, 20), (255, 0, 0)).save(tmp_path / "image.png")
        doc = tmp_path / "doc.svg"
        doc.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
            '<image href="image.png" x="10" y="20" width="100" height="100"/></svg>'
        )
        image = find_image_in_drawing(svg2rlg(str(doc)))
        assert (image.x, image.y, image.width, image.height) == pytest.approx(
            (10, 45 + 50, 100, 50)
        )


class TestFileImageFormats:
    """The decoder of an image referred to by its path is not chosen freely."""

    @staticmethod
    def _convert(tmp_path, name: str, data: bytes):
        (tmp_path / name).write_bytes(data)
        doc = tmp_path / "doc.svg"
        doc.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            f'<image href="{name}" width="10" height="10"/></svg>'
        )
        drawing = svg2rlg(str(doc))
        renderPDF.drawToString(drawing)
        return drawing

    @pytest.mark.parametrize("name", ["avatar.png", "photo.jpg", "image.eps"])
    def test_eps_is_not_decoded(self, tmp_path, name, monkeypatch):
        """An EPS file, whatever its name, would run Ghostscript."""

        def fail(*args, **kwargs):
            raise AssertionError("Ghostscript must not be run")

        monkeypatch.setattr(EpsImagePlugin, "Ghostscript", fail)
        drawing = self._convert(tmp_path, name, TestDataUriImageFormats.EPS)
        assert find_image_in_drawing(drawing) is None

    @pytest.mark.parametrize("fmt", FILE_IMAGE_FORMATS)
    def test_image_formats_are_decoded(self, tmp_path, fmt):
        buffer = BytesIO()
        if fmt == "CUR":
            # Pillow cannot save a cursor: it is an icon with bitmap frames and
            # another type in the header
            PILImage.new("RGBA", (4, 4), (255, 0, 0, 255)).save(
                buffer, "ICO", sizes=[(4, 4)], bitmap_format="bmp"
            )
            data = buffer.getvalue()
            data = data[:2] + b"\x02\x00" + data[4:]
        else:
            # An icon needs its sizes: Pillow 12.3 writes none that are smaller
            # than its default ones, and saves an icon that it cannot open
            options = {"sizes": [(4, 4)]} if fmt == "ICO" else {}
            PILImage.new("RGB", (4, 4), (255, 0, 0)).save(buffer, fmt, **options)
            data = buffer.getvalue()
        drawing = self._convert(tmp_path, f"image.{fmt.lower()}", data)
        assert find_image_in_drawing(drawing) is not None

    def test_format_unknown_to_pillow_is_ignored(self, tmp_path, monkeypatch):
        """AVIF is not known to Pillow before 11.3: that must not break images."""
        monkeypatch.setattr(
            svglib_module, "FILE_IMAGE_FORMATS", ("NOSUCHFORMAT", "PNG")
        )
        buffer = BytesIO()
        PILImage.new("RGB", (4, 4), (255, 0, 0)).save(buffer, "PNG")
        drawing = self._convert(tmp_path, "image.png", buffer.getvalue())
        assert find_image_in_drawing(drawing) is not None

    @pytest.mark.parametrize("fmt", ["ICNS", "QOI", "SGI"])
    def test_other_image_formats_are_skipped(self, tmp_path, fmt):
        """Only the listed formats are decoded, however harmless the others are."""
        buffer = BytesIO()
        try:
            PILImage.new("RGB", (4, 4), (255, 0, 0)).save(buffer, fmt)
        except (OSError, KeyError, ValueError):
            pytest.skip(f"Pillow cannot save {fmt} here")
        drawing = self._convert(tmp_path, f"image.{fmt.lower()}", buffer.getvalue())
        assert find_image_in_drawing(drawing) is None

    def test_image_over_the_pixel_limit_is_skipped(self, tmp_path, monkeypatch):
        """Pillow refuses a huge image; the image is skipped, not the document."""
        monkeypatch.setattr(PILImage, "MAX_IMAGE_PIXELS", 10)
        buffer = BytesIO()
        PILImage.new("RGB", (20, 20), (255, 0, 0)).save(buffer, "PNG")
        drawing = self._convert(tmp_path, "big.png", buffer.getvalue())
        assert find_image_in_drawing(drawing) is None


class TestImageFileChecks:
    """An image file that many <use> elements bring in is checked once."""

    @staticmethod
    def _svg(tmp_path, name, uses):
        doc = tmp_path / "doc.svg"
        doc.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
            f'<defs><g id="g"><image href="{name}" width="10" height="10"/></g></defs>'
            + '<use href="#g"/>' * uses
            + "</svg>"
        )
        return doc

    def test_image_is_decoded_once_for_many_uses(self, tmp_path, monkeypatch):
        PILImage.new("RGB", (40, 20), (255, 0, 0)).save(tmp_path / "pic.png")
        decoded = []
        pdf_image = svglib_module.PDFImage

        def counting(path, *args, **kwargs):
            decoded.append(path)
            return pdf_image(path, *args, **kwargs)

        monkeypatch.setattr(svglib_module, "PDFImage", counting)
        drawing = svg2rlg(str(self._svg(tmp_path, "pic.png", 30)))
        assert find_image_in_drawing(drawing) is not None
        assert len(decoded) == 1

    def test_unreadable_image_is_skipped_and_reported_once(self, tmp_path, caplog):
        (tmp_path / "bad.png").write_bytes(b"not an image")
        with caplog.at_level("ERROR", logger="svglib.svglib"):
            drawing = svg2rlg(str(self._svg(tmp_path, "bad.png", 5)))
        assert drawing is not None
        assert find_image_in_drawing(drawing) is None
        assert len([r for r in caplog.records if "Unable to read" in r.message]) == 1
