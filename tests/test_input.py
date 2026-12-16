"""Conversion of the different kinds of SVG sources (svg2rlg input)."""

import gzip
import io
import os
import pathlib
import textwrap
from tempfile import NamedTemporaryFile

import pytest
from PIL import Image as PILImage
from reportlab.graphics import renderPDF

from svglib import svglib
from tests.utils import find_image_in_drawing


class TestSvg2rlgInput:
    test_content = textwrap.dedent(
        """\
        <?xml version="1.0"?>
        <svg xmlns="http://www.w3.org/2000/svg"
             width="1200" height="800"
             viewBox="0 0 36 24">
            <rect y="10" width="36" height="4"/>
        </svg>
    """
    )

    def test_path_as_string_input(self):
        try:
            with NamedTemporaryFile(mode="w", suffix=".svg", delete=False) as fp:
                fp.write(self.test_content)
                file_path = fp.name
            drawing = svglib.svg2rlg(file_path)
            assert drawing is not None
        finally:
            os.unlink(file_path)

    def test_path_as_pathlib_input(self):
        try:
            with NamedTemporaryFile(mode="w", suffix=".svg", delete=False) as fp:
                fp.write(self.test_content)
                file_path = pathlib.Path(fp.name)
            drawing = svglib.svg2rlg(file_path)
            assert drawing is not None
        finally:
            os.unlink(file_path)

    def test_filelike_input(self):
        drawing = svglib.svg2rlg(io.StringIO(self.test_content))
        assert drawing is not None

    def test_filehandle_input(self):
        try:
            with NamedTemporaryFile(mode="w", suffix=".svg", delete=False) as fp:
                fp.write(self.test_content)
                file_path = fp.name
            with open(file_path, "rb") as fp:
                drawing = svglib.svg2rlg(fp)
                assert drawing is not None
        finally:
            os.unlink(file_path)

    @pytest.mark.parametrize("suffix", [".svgz", ".SVGZ"])
    @pytest.mark.parametrize("path_type", [str, pathlib.Path])
    def test_svgz_preserves_sibling_svg(self, tmp_path, suffix, path_type):
        source = tmp_path / f"drawing{suffix}"
        source.write_bytes(gzip.compress(self.test_content.encode()))
        compressed = source.read_bytes()
        sibling = source.with_suffix(suffix[:-1])
        sibling.write_bytes(b"an independent SVG file")

        drawing = svglib.svg2rlg(path_type(source))

        assert drawing is not None
        assert drawing.contents
        assert sibling.exists()
        assert sibling.read_bytes() == b"an independent SVG file"
        assert source.read_bytes() == compressed

    def test_svgz_invalid_xml_leaves_no_intermediate(self, tmp_path):
        source = tmp_path / "invalid.svgz"
        source.write_bytes(gzip.compress(b"not an XML document"))

        assert svglib.svg2rlg(source) is None
        assert list(tmp_path.iterdir()) == [source]

    @staticmethod
    def _rects(count: int) -> bytes:
        rects = "".join('<rect width="1" height="1"/>' for _ in range(count))
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9">'
        return f"{svg}{rects}</svg>".encode()

    def test_svgz_is_not_unpacked_past_the_limit(self, tmp_path, monkeypatch, caplog):
        """A small .svgz that holds a huge document is refused."""
        xml = self._rects(2000)
        source = tmp_path / "bomb.svgz"
        source.write_bytes(gzip.compress(xml))
        assert source.stat().st_size < len(xml) / 10

        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", len(xml) - 1)
        assert svglib.svg2rlg(source) is None
        assert "MAX_SVGZ_BYTES" in caplog.text

    @pytest.mark.parametrize("name", ["bomb.svg", "bomb", "bomb.png", "bomb.SVG"])
    @pytest.mark.parametrize("path_type", [str, pathlib.Path])
    def test_gzip_file_with_any_name_is_not_unpacked_past_the_limit(
        self, tmp_path, monkeypatch, caplog, name, path_type
    ):
        """libxml2 unpacks a gzip file whatever its name, so the limit must apply."""
        xml = self._rects(2000)
        source = tmp_path / name
        source.write_bytes(gzip.compress(xml))
        assert source.stat().st_size < len(xml) / 10

        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", len(xml) - 1)
        assert svglib.svg2rlg(path_type(source)) is None
        assert "MAX_SVGZ_BYTES" in caplog.text

    def test_gzip_file_with_any_name_of_the_size_of_the_limit_is_converted(
        self, tmp_path, monkeypatch
    ):
        xml = self._rects(2000)
        source = tmp_path / "drawing.svg"
        source.write_bytes(gzip.compress(xml))

        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", len(xml))
        assert svglib.svg2rlg(str(source)) is not None

    def test_external_gzip_file_is_not_unpacked_past_the_limit(
        self, tmp_path, monkeypatch, caplog
    ):
        """An svg that a <use> refers to is read by the same loader."""
        xml = self._rects(2000)
        (tmp_path / "other.svg").write_bytes(gzip.compress(xml))
        main = tmp_path / "main.svg"
        main.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:xlink="http://www.w3.org/1999/xlink" width="9" height="9">'
            '<use xlink:href="other.svg"/></svg>'
        )
        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", len(xml) - 1)
        svglib.svg2rlg(str(main))
        assert "MAX_SVGZ_BYTES" in caplog.text

    def test_plain_file_is_not_limited(self, tmp_path, monkeypatch):
        xml = self._rects(2000)
        source = tmp_path / "plain.svg"
        source.write_bytes(xml)

        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", 100)
        assert svglib.svg2rlg(str(source)) is not None

    def test_svgz_of_the_size_of_the_limit_is_converted(self, tmp_path, monkeypatch):
        xml = self._rects(2000)
        source = tmp_path / "drawing.svgz"
        source.write_bytes(gzip.compress(xml))

        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", len(xml))
        drawing = svglib.svg2rlg(source)
        assert drawing is not None
        assert len(drawing.contents[0].contents) == 2000

    def test_gzip_file_object_is_limited_too(self, tmp_path, monkeypatch):
        xml = self._rects(2000)
        source = tmp_path / "bomb.svgz"
        source.write_bytes(gzip.compress(xml))

        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", len(xml) - 1)
        with gzip.GzipFile(source, "rb") as file:
            assert svglib.svg2rlg(file) is None

    def test_svgz_is_read_only_up_to_the_limit(self, tmp_path, monkeypatch):
        """The rest of the file is not unpacked, so memory stays bounded."""
        source = tmp_path / "bomb.svgz"
        source.write_bytes(gzip.compress(self._rects(20000)))
        unpacked = []

        class Counting(gzip.GzipFile):
            def read(self, size=-1):
                data = super().read(size)
                unpacked.append(len(data))
                return data

        monkeypatch.setattr(svglib, "MAX_SVGZ_BYTES", 10_000)
        with Counting(source, "rb") as file:
            assert svglib.svg2rlg(file) is None
        assert sum(unpacked) <= 10_000 + 1

    def test_svgz_resolves_relative_image(self, tmp_path, monkeypatch):
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        PILImage.new("RGB", (2, 2), (12, 34, 56)).save(source_dir / "pixel.png")
        source = source_dir / "drawing.svgz"
        source.write_bytes(
            gzip.compress(
                b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
                b'<image href="pixel.png" width="4" height="4"/></svg>'
            )
        )
        monkeypatch.chdir(tmp_path)

        drawing = svglib.svg2rlg(source)

        assert drawing is not None
        image = find_image_in_drawing(drawing)
        assert image is not None
        with PILImage.open(image.path) as pixels:
            assert pixels.getpixel((0, 0)) == (12, 34, 56)
        assert renderPDF.drawToString(drawing).startswith(b"%PDF-")
        assert not source.with_suffix(".svg").exists()
