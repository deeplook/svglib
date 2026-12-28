"""A library for reading and converting SVG files.

This module provides a converter from SVG to ReportLab Graphics (RLG) drawings.
It handles basic shapes, paths, and simple text elements.

The intended usage is either as a module within other projects or from the
command-line for converting SVG files to PDF. It also supports gzip-compressed
SVG files with the .svgz extension.

Example:
    To convert an SVG file to a ReportLab Drawing object::

        from svglib.svglib import svg2rlg
        drawing = svg2rlg("foo.svg")

    To convert an SVG file to a PDF from the command-line::

        $ python -m svglib foo.svg
"""

import base64
import colorsys
import copy
import gzip
import itertools
import logging
import math
import os
import pathlib
import re
import shlex
from collections import defaultdict, namedtuple
from collections.abc import Callable
from io import BytesIO
from typing import (
    IO,
    Any,
    BinaryIO,
    Optional,
    TextIO,
    TypedDict,
    Union,
    cast,
)

from PIL import Image as PILImage
from reportlab.graphics.renderSVG import SVGCanvas
from reportlab.graphics.shapes import (
    _CLOSEPATH,
    Circle,
    DirectDraw,
    Drawing,
    Ellipse,
    Group,
    Image,
    Line,
    Path,
    Polygon,
    PolyLine,
    Rect,
    Shape,
    SolidShape,
    String,
    _renderPath,
)
from reportlab.lib import colors
from reportlab.lib.attrmap import AttrMap, AttrMapValue
from reportlab.lib.units import toLength
from reportlab.lib.validators import isAnything
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import FILL_EVEN_ODD, FILL_NON_ZERO
from reportlab.pdfgen.pdfimages import PDFImage

try:
    from reportlab.graphics.transform import mmult
except ImportError:
    # Before Reportlab 3.5.61
    from reportlab.graphics.shapes import mmult

import cssselect2
import tinycss2
from lxml import etree

from .fonts import (
    DEFAULT_FONT_NAME,
    DEFAULT_FONT_SIZE,
    DEFAULT_FONT_STYLE,
    DEFAULT_FONT_WEIGHT,
    get_global_font_map,
)
from .fonts import (
    find_font as _fonts_find_font,
)

# To keep backward compatibility, since those functions where previously part of
# the svglib module
from .fonts import (
    register_font as _fonts_register_font,
)
from .utils import (
    PathSampler,
    bezier_arc_from_end_points,
    convert_quadratic_to_cubic_path,
    flatten_path,
    normalise_svg_path,
    place_glyphs_on_path,
    separate_numbers,
)

# SVG user units are px; ReportLab works in points.  1 px = 0.75 pt (96 dpi / 72 dpi).
PX_TO_PT = 0.75

# An SVG source accepted by the public API: a path, a path-like object, or an
# already-open binary/text file object.
SVGSource = Union[str, os.PathLike[str], BinaryIO, TextIO, IO[bytes], gzip.GzipFile]

# A single gradient stop: (offset, ReportLab color). The color is untyped
# because ReportLab ships no stubs.
GradientStop = tuple[float, Any]


class _GradientDefBase(TypedDict):
    """Keys always present on a parsed gradient definition."""

    type: str  # "linear" or "radial"
    stops: list[GradientStop]
    href: Optional[str]


class _GradientDef(_GradientDefBase, total=False):
    """Keys present when the element sets them (the others come from its href)."""

    gradientUnits: str
    gradientTransform: str
    spreadMethod: str
    # Geometry keys present depending on ``type`` (linear vs radial)
    # linearGradient
    x1: float
    y1: float
    x2: float
    y2: float
    # radialGradient
    cx: float
    cy: float
    r: float
    fx: float
    fy: float
    # The geometry keys that the element wrote as a percentage, as a fraction. A
    # gradient in user space units takes them of the viewport, once the units are
    # known, as the gradient it refers to by href can set them
    percents: dict[str, float]


def _convert_palette_to_rgba(image: PILImage.Image) -> PILImage.Image:
    """Convert a palette-based image with transparency to RGBA format.

    This function checks if a PIL Image is in palette mode ('P') and has
    transparency information. If so, it converts the image to RGBA to prevent
    potential warnings or errors during processing.

    Args:
        image: The input PIL Image object.

    Returns:
        The converted RGBA PIL Image object if changes were made, otherwise
        the original image.
    """
    if image.mode == "P" and "transparency" in image.info:
        # Convert palette image with transparency to RGBA
        return image.convert("RGBA")
    return image


def register_font(
    font_name: str,
    font_path: Optional[str] = None,
    weight: str = "normal",
    style: str = "normal",
    rlgFontName: Optional[str] = None,
) -> tuple[Optional[str], bool]:
    """Register a font for use in SVG processing.

    This function serves as a backward-compatible wrapper for the font
    registration logic defined in the `svglib.fonts` module.

    Args:
        font_name: The name of the font to register.
        font_path: The file path to the font file (optional).
        weight: The font weight (e.g., 'normal', 'bold').
        style: The font style (e.g., 'normal', 'italic').
        rlgFontName: The ReportLab-specific font name (optional).

    Returns:
        A tuple containing the registered font name and a boolean indicating
        if the registration was successful.
    """
    return _fonts_register_font(font_name, font_path, weight, style, rlgFontName)


def find_font(
    font_name: str, weight: str = "normal", style: str = "normal"
) -> tuple[str, bool]:
    """Find a registered font by its properties.

    This function serves as a backward-compatible wrapper for the font
    finding logic defined in the `svglib.fonts` module.

    Args:
        font_name: The name of the font to find.
        weight: The font weight to match.
        style: The font style to match.

    Returns:
        A tuple containing the matched font name and a boolean indicating
        if an exact match was found.
    """
    return _fonts_find_font(font_name, weight, style)


XML_NS = "http://www.w3.org/XML/1998/namespace"
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"

# A sentinel to identify a situation where a node reference a fragment not yet defined.
DELAYED = object()

# The formats Pillow may decode for an image embedded as a data: URI, which the
# reader limits to PNG and JPEG. Left to choose the decoder from the bytes, it
# opens an EPS file labeled image/png, and runs Ghostscript on it at rendering.
DATA_URI_IMAGE_FORMATS = ("PNG", "JPEG")

# The raster image formats Pillow may decode for an image that an <image> refers to
# by its path. Left to choose the decoder from the bytes, it opens an EPS file with
# any name, such as an uploaded "avatar.png", and runs Ghostscript on it. A format
# of a Pillow plugin, such as HEIC with pillow-heif, can be added to this tuple.
FILE_IMAGE_FORMATS = (
    "PNG",
    "JPEG",
    "GIF",
    "BMP",
    "DIB",
    "TIFF",
    "WEBP",
    "AVIF",
    "ICO",
    "CUR",
    "PPM",
    "TGA",
    "PCX",
    "JPEG2000",
)


def _file_image_formats() -> tuple[str, ...]:
    """Return the formats of FILE_IMAGE_FORMATS that this Pillow knows.

    Pillow raises KeyError for a format name it has no plugin for, such as AVIF in
    versions before 11.3, so only the registered names are passed to it.
    """
    PILImage.init()
    return tuple(name for name in FILE_IMAGE_FORMATS if name in PILImage.OPEN)


# Max size of a gzip-compressed SVG (.svgz) after it is unpacked. A gzip file can
# hold about 1000 times its size, so a limit on the size of the file does not bound
# the document that is read from it. Parsing takes about 22 bytes of memory per byte
# of XML, and converting about 100, so this is about 0.4 and 1.5 GB. A hand-drawn
# SVG is well under 5 MB, and one with large embedded images, which gzip does not
# shrink, is the kind that can go over; raise the limit for such files.
MAX_SVGZ_BYTES = 16 * 1024 * 1024


class _UnpackLimit:
    """A file-like object that reads from a source up to a number of bytes.

    Reading past the limit raises an OSError, so that a document in a compressed
    file is not unpacked to a size much larger than the file.
    """

    def __init__(self, source: Any, limit: int) -> None:
        self._source = source
        self._limit = limit
        self._count = 0

    def read(self, size: Optional[int] = -1) -> bytes:
        # Never ask the source for more than one byte past the limit
        remaining = self._limit - self._count
        if size is None or size < 0 or size > remaining + 1:
            size = remaining + 1
        data: bytes = self._source.read(size)
        self._count += len(data)
        if self._count > self._limit:
            raise OSError(
                f"the unpacked file is larger than {self._limit} bytes (MAX_SVGZ_BYTES)"
            )
        return data


# Max number of <use> expansions per document, external SVGs included.
MAX_USE_EXPANSIONS = 10_000
# Max cost of the elements cloned by all <use> expansions of a document, external
# SVGs included. Every expansion copies and renders its whole target, so the
# number of expansions alone doesn't bound the work. An element costs 1, plus 1 for
# each USE_CHARS_PER_COST characters of its attributes and text, as a long `d`
# or `points` costs more to copy and to convert than a short one.
MAX_USE_CLONED_ELEMENTS = 20_000
USE_CHARS_PER_COST = 100
# Max number of links followed in a chain of <clipPath>, each with a clip-path that
# refers to the next. A link past the limit is ignored with a warning. The chain is
# built with a call per link and is copied for every element that refers to it.
MAX_CLIP_PATH_CHAIN = 32
# Max number of links followed in a chain of gradients, each with an href to the
# next. A link past the limit is ignored with a warning. A gradient is resolved once
# per id, but the chain is walked for each id, so its length bounds the work.
MAX_GRADIENT_CHAIN = 32

logger = logging.getLogger(__name__)

Box = namedtuple("Box", ["x", "y", "width", "height"])

# SVG feature strings supported by svglib, used for <switch> evaluation.
# Stored in lowercase for case-insensitive matching.
# SVG 1.1: https://www.w3.org/TR/SVG11/feature.html
# SVG 1.2 Tiny: https://www.w3.org/TR/SVGTiny12/feature.html
SUPPORTED_SVG_FEATURES = frozenset(
    f.lower()
    for f in [
        # SVG 1.1 features
        "http://www.w3.org/TR/SVG11/feature#SVG",
        "http://www.w3.org/TR/SVG11/feature#SVGDOM",
        "http://www.w3.org/TR/SVG11/feature#SVG-static",
        "http://www.w3.org/TR/SVG11/feature#SVGDOM-static",
        "http://www.w3.org/TR/SVG11/feature#CoreAttribute",
        "http://www.w3.org/TR/SVG11/feature#Structure",
        "http://www.w3.org/TR/SVG11/feature#BasicStructure",
        "http://www.w3.org/TR/SVG11/feature#ConditionalProcessing",
        "http://www.w3.org/TR/SVG11/feature#Style",
        "http://www.w3.org/TR/SVG11/feature#ViewportAttribute",
        "http://www.w3.org/TR/SVG11/feature#Shape",
        "http://www.w3.org/TR/SVG11/feature#BasicText",
        "http://www.w3.org/TR/SVG11/feature#Image",
        "http://www.w3.org/TR/SVG11/feature#BasicPaintAttribute",
        "http://www.w3.org/TR/SVG11/feature#OpacityAttribute",
        "http://www.w3.org/TR/SVG11/feature#BasicGraphicsAttribute",
        "http://www.w3.org/TR/SVG11/feature#Clip",
        "http://www.w3.org/TR/SVG11/feature#BasicClip",
        "http://www.w3.org/TR/SVG11/feature#ColorProfile",
        "http://www.w3.org/TR/SVG11/feature#Gradient",
        "http://www.w3.org/TR/SVG11/feature#Pattern",
        "http://www.w3.org/TR/SVG11/feature#XlinkAttribute",
        "http://www.w3.org/TR/SVG11/feature#Font",
        "http://www.w3.org/TR/SVG11/feature#BasicFont",
        "http://www.w3.org/TR/SVG11/feature#PaintAttribute",
        "http://www.w3.org/TR/SVG11/feature#GraphicsAttribute",
        # SVG 1.2 Tiny features
        "http://www.w3.org/Graphics/SVG/feature/1.2/#SVG-static",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#CoreAttribute",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#Structure",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#ConditionalProcessing",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#ConditionalProcessingAttribute",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#Image",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#Shape",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#Text",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#PaintAttribute",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#OpacityAttribute",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#GraphicsAttribute",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#Gradient",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#XlinkAttribute",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#Font",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#Hyperlinking",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#ExternalResourcesRequired",
        "http://www.w3.org/Graphics/SVG/feature/1.2/#NavigationAttribute",
    ]
)

split_whitespace = re.compile(r"[^ \t\r\n\f]+").findall


class NoStrokePath(Path):
    """A Path object that never has a stroke width.

    This class is used to create filled shapes from unclosed paths, where
    only the fill should be rendered and the stroke should be ignored.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the path, optionally copying state from another shape."""
        copy_from = kwargs.pop("copy_from", None)
        super().__init__(*args, **kwargs)
        if copy_from:
            self.__dict__.update(copy.deepcopy(copy_from.__dict__))

    def getProperties(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return the properties of the path, ensuring no stroke is applied."""
        props: dict[str, Any] = super().getProperties(*args, **kwargs)
        if "strokeWidth" in props:
            props["strokeWidth"] = 0
        if "strokeColor" in props:
            props["strokeColor"] = None
        return props


class ClippingPath(Path):
    """A Path object used for defining a clipping region.

    This path will not be rendered with a fill or stroke but will be used
    as a clipping mask for other shapes.
    """

    _attrMap = AttrMap(
        BASE=Path,
        outer=AttrMapValue(isAnything, desc="The clipping path that clips this one"),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the clipping path, optionally copying state from another shape."""
        copy_from = kwargs.pop("copy_from", None)
        Path.__init__(self, *args, **kwargs)
        # The clipping path of the clip-path attribute of a <clipPath>, which
        # clips the clipping path itself
        self.outer: Optional[ClippingPath] = None
        if copy_from:
            # The clipping path of the clip-path attribute is never changed, so it
            # is shared: copying a chain of them for every element is costly.
            # The points and the operators are shared too: they are never changed
            # after the clipping path is built, and copying them for every element
            # that refers to it made a large clipping path cost memory and time
            # in proportion to the number of elements.
            shared = ("outer", "points", "operators")
            state = {k: v for k, v in copy_from.__dict__.items() if k not in shared}
            self.__dict__.update(copy.deepcopy(state))
            self.outer = getattr(copy_from, "outer", None)
            # (set in the dict: setting them checks every number in the list)
            for name in ("points", "operators"):
                if name in copy_from.__dict__:
                    self.__dict__[name] = copy_from.__dict__[name]
        self.isClipPath = 1

    def getProperties(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return the properties of the path, ensuring no fill or stroke."""
        props: dict[str, Any] = Path.getProperties(self, *args, **kwargs)
        if "fillColor" in props:
            props["fillColor"] = None
        if "strokeColor" in props:
            props["strokeColor"] = None
        return props


class _BoundingBoxClippingPath(ClippingPath):
    """A clipping path whose coordinates are fractions of the clipped bounding box.

    It stands for a <clipPath> with clipPathUnits="objectBoundingBox". It is
    replaced by a ClippingPath in user units once the bounding box is known.
    """

    # The transform of the <clipPath>, applied once the path is in user units
    _matrix: Optional[tuple[float, ...]] = None


def _transform_points(points: list[float], matrix: tuple[float, ...]) -> list[float]:
    """Return the x, y pairs of a path transformed by an SVG matrix."""
    a, b, c, d, e, f = matrix
    result = []
    for x, y in zip(points[::2], points[1::2]):
        result += [a * x + c * y + e, b * x + d * y + f]
    return result


def _bounds_of(shape: Any) -> Optional[tuple[float, ...]]:
    """Return the bounds (x0, y0, x1, y1) of a shape, or None if it has none.

    A group without content, or with content that is not drawn, has no bounds, and
    nor has a clip path without points.
    """
    try:
        return cast(Optional[tuple[float, ...]], shape.getBounds())
    except ValueError:
        return None


def _clip_to_bounds(clipping: Any, bounds: Optional[tuple[float, ...]]) -> Any:
    """Return the clipping path in user units, in the bounding box of its element.

    A clipping path in the units of the bounding box is stretched with the box:
    its coordinates are fractions of the width and the height. Any other
    clipping path is returned as it is.
    """
    if not isinstance(clipping, _BoundingBoxClippingPath):
        return clipping
    if bounds is None:
        width = height = x0 = y0 = 0.0
    else:
        x0, y0, x1, y1 = bounds
        width, height = x1 - x0, y1 - y0
    if not width or not height:
        # an element without area has no bounding box and is not drawn
        nothing = ClippingPath()
        nothing.moveTo(0, 0)
        nothing.closePath()
        return nothing
    result = ClippingPath(copy_from=clipping)
    result.points = [
        x0 + value * width if i % 2 == 0 else y0 + value * height
        for i, value in enumerate(clipping.points)
    ]
    if clipping._matrix:
        result.points = _transform_points(result.points, clipping._matrix)
    return result


def _clip_items(
    clipping: Any,
    get_bounds: Optional[Callable[[], Optional[tuple[float, ...]]]] = None,
) -> list[Any]:
    """Return the clipping paths to apply to an element, the outer one first.

    A <clipPath> with a clip-path attribute is clipped by that clipping path, so
    the element is clipped by both of them. `get_bounds` gives the bounding box
    of the element, and is only called for a clipping path in the units of the
    bounding box; without it, such a clipping path is used as it is.
    """
    if get_bounds is not None and isinstance(clipping, _BoundingBoxClippingPath):
        clipping = _clip_to_bounds(clipping, get_bounds())
    items = [clipping]
    if clipping.outer is not None:
        items = _clip_items(clipping.outer, get_bounds) + items
    return items


# CSS named colors that ReportLab lacks or defines differently (CSS Color 4).
_CSS_NAMED_COLORS = {
    "darkseagreen": "#8fbc8f",  # ReportLab: #8fbc8b
    "lightgray": "#d3d3d3",  # ReportLab has only "lightgrey"
    "rebeccapurple": "#663399",
}

# CSS custom properties, such as --color, are kept on the nodes with this prefix
_CUSTOM_PROPERTY_PREFIX = "__var"
_CUSTOM_PROPERTY_NAME_RE = re.compile(r"--[\w-]+")
# var() inside the custom properties and fallbacks of a value, at most
_MAX_VAR_DEPTH = 16
# The depth does not limit the work: custom properties that each use the next one
# several times multiply it on every level. The var() replaced by one substitution,
# and the length of its result, are limited too; a value over either is invalid.
_MAX_VAR_REPLACEMENTS = 1000
_MAX_VAR_LENGTH = 100_000
# The characters that matter to find the end of a var(): a scan that jumps from one to
# the next does not step through a long fallback character by character.
_VAR_DELIMITER_RE = re.compile(r"[(),]")


class _VarExpansion:
    """The work of one substitution of var(), shared by all the var() it reaches.

    A custom property is resolved once, however many times it is referenced, so
    that the size of its value is paid once and not at each reference.
    """

    def __init__(self) -> None:
        self.replacements_left = _MAX_VAR_REPLACEMENTS
        # (id of the node that declares it, name) -> its value; an invalid one is
        # not kept, as it can depend on the budget of the expansion that found it
        self.resolved: dict[tuple[int, str], Optional[str]] = {}


# rgb(), rgba(), hsl() and hsla(), without the "a" in the first group
_RGB_HSL_RE = re.compile(r"(rgb|hsl)a?\((.*)\)")
# An hsl() hue may have an angle unit (CSS Color 4 §7); ReportLab only reads numbers.
_HSL_HUE_ANGLE_RE = re.compile(
    r"(hsla?\(\s*)([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)(deg|grad|rad|turn)"
)
_DEGREES_PER_ANGLE_UNIT = {"deg": 1.0, "grad": 0.9, "rad": 180 / math.pi, "turn": 360.0}


def _parse_number(value: Union[str, float]) -> float:
    """Return the number in ``value`` as a float.

    A value that is not a number, and the non-finite ones (``nan``, ``inf``,
    ``1e999``), raise ValueError: SVG treats them as invalid, so the caller can
    ignore the value as browsers do.
    """
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"not a finite number: {value!r}")
    return number


_FONT_SIZE_RE = re.compile(
    r"^(?:\d*\.?\d+(?:px|pt|pc|cm|mm|in|em|ex|rem|%)"
    r"|xx-small|x-small|small|medium|large|x-large|xx-large|larger|smaller)"
    r"(?:/.*)?$"
)
# CSS absolute-size keywords in px, with medium the 16px default (CSS Fonts 4 §2.5).
_FONT_SIZE_KEYWORDS = {
    "xx-small": 9.0,
    "x-small": 10.0,
    "small": 13.0,
    "medium": 16.0,
    "large": 18.0,
    "x-large": 24.0,
    "xx-large": 32.0,
    "xxx-large": 48.0,
}
_FONT_WEIGHTS = {"bold", "bolder", "lighter"} | {str(w) for w in range(100, 1000, 100)}


def _parse_font_shorthand(value: str) -> dict[str, str]:
    """Expand a CSS ``font`` shorthand into the font properties svglib reads.

    ``font: italic bold 12px/1.5 "Open Sans", serif`` gives ``font-style``,
    ``font-weight``, ``font-size`` and ``font-family``. Like CSS, the shorthand
    resets the style and weight it does not mention to ``normal``. Values
    without both a size and a family are invalid and give an empty dict.
    """
    tokens = value.split()
    for index, token in enumerate(tokens):
        if not _FONT_SIZE_RE.match(token):
            continue
        rest = tokens[index + 1 :]
        if "/" not in token and rest and rest[0].startswith("/"):
            # Line height as separate tokens: "12px / 1.5" or "12px /1.5".
            rest = rest[2:] if rest[0] == "/" else rest[1:]
        family = " ".join(rest)
        if not family:
            return {}
        style = weight = "normal"
        for prefix in tokens[:index]:
            if prefix in ("italic", "oblique"):
                style = prefix
            elif prefix in _FONT_WEIGHTS:
                weight = prefix
        return {
            "font-style": style,
            "font-weight": weight,
            "font-size": token.split("/")[0],
            "font-family": family,
        }
    return {}


def _expand_font_shorthand(declarations: dict[str, str]) -> dict[str, str]:
    """Replace a ``font`` declaration with its longhand properties, keeping order."""
    if "font" not in declarations:
        return declarations
    expanded: dict[str, str] = {}
    for key, val in declarations.items():
        if key == "font":
            expanded.update(_parse_font_shorthand(val))
        else:
            expanded[key] = val
    return expanded


def _parse_declarations_with_importance(
    content: Any,
) -> tuple[dict[str, str], set[str]]:
    """Parse CSS declarations (a style attribute or a rule body) into a dict.

    Uses tinycss2 rather than splitting on ":" and ";", so values that contain
    those characters, such as ``url(http://...)`` or a data URL, stay intact.
    Malformed declarations are skipped. Property names are lowercased, as CSS
    ignores their case, except for custom properties such as ``--Color``. The
    names of the ``!important`` declarations are returned too: as in CSS, a later
    declaration of the same property does not replace an important one, unless it
    is important too.
    """
    declarations: dict[str, str] = {}
    important: set[str] = set()
    for decl in tinycss2.parse_declaration_list(
        content, skip_comments=True, skip_whitespace=True
    ):
        if decl.type != "declaration":
            continue
        name = decl.name if decl.name.startswith("--") else decl.lower_name
        if name in important and not decl.important:
            continue
        declarations[name] = tinycss2.serialize(decl.value).strip()
        if decl.important:
            important.add(name)
    return declarations, important


def _parse_declarations(content: Any) -> dict[str, str]:
    """Parse CSS declarations into a dict, without their importance."""
    return _parse_declarations_with_importance(content)[0]


class CSSMatcher(cssselect2.Matcher):
    """A CSS matcher to handle styles defined in SVG <style> elements."""

    def add_styles(self, style_content: str) -> None:
        """Parse a string of CSS rules and add them to the matcher.

        Args:
            style_content: A string containing CSS rules.
        """
        rules = tinycss2.parse_stylesheet(
            style_content, skip_comments=True, skip_whitespace=True
        )

        for rule in rules:
            if rule.type != "qualified-rule" or not rule.prelude:
                continue
            try:
                selectors = cssselect2.compile_selector_list(rule.prelude)
            except cssselect2.SelectorError:
                # A rule with an invalid selector is skipped, as in browsers
                logger.warning(
                    "Ignoring a CSS rule with an invalid selector: %s",
                    tinycss2.serialize(rule.prelude).strip(),
                )
                continue
            selector_string = tinycss2.serialize(rule.prelude)
            declarations, important = _parse_declarations_with_importance(rule.content)
            content_dict = _expand_font_shorthand(declarations)
            payload = (selector_string, content_dict, important)
            for selector in selectors:
                self.add_selector(selector, payload)


# Attribute converters (from SVG to RLG)


def _current_color(ac: "Svg2RlgAttributeConverter", node: Any) -> str:
    """Return the color that currentColor stands for on a node.

    It is the color property of the node or of its closest ancestor that sets one.
    A color of currentColor or inherit is the one of the parent.
    """
    while node is not None:
        value = _without_important(ac.findAttr(node, "color"))
        if value.lower() not in ("", "currentcolor", "inherit"):
            return value
        node = node.parent
    return "black"


# The units of the CSS transform property, as in style="transform: rotate(45deg)",
# and the factor that gives the user units for lengths and degrees for angles.
_TRANSFORM_UNITS = {
    "px": 1.0,
    "deg": 1.0,
    "grad": 0.9,
    "rad": 180 / math.pi,
    "turn": 360.0,
}
# A match starts only at the start of a number, and there is one way to split its
# digits, so a long run of digits is read in linear time.
_TRANSFORM_UNIT_RE = re.compile(
    r"(?<![\d.])([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"(px|deg|grad|rad|turn)\b"
)


def _convert_transform_unit(match: re.Match[str]) -> str:
    """Return a number with a unit, in user units for a length and in degrees."""
    return repr(float(match.group(1)) * _TRANSFORM_UNITS[match.group(2)])


class AttributeConverter:
    """An abstract class for converting SVG attributes to ReportLab properties."""

    def __init__(self) -> None:
        """Initialize the converter's per-render state (CSS rules, boxes, caches)."""
        self.css_rules: Optional[CSSMatcher] = None
        self.main_box: Optional[Box] = None
        # Resolved once at render time from the root <svg> font-size; used by rem.
        self.root_font_size: float = DEFAULT_FONT_SIZE / PX_TO_PT  # 16 px default
        # Per-rendering cache of resolved custom properties: (id(node), name) -> value.
        self._resolved_vars: dict[tuple[int, str], Optional[str]] = {}

    def set_box(self, main_box: Optional[Box]) -> None:
        """Set the main viewbox for resolving percentage-based units.

        Args:
            main_box: A Box tuple representing the main viewbox.
        """
        self.main_box = main_box

    def parseMultiAttributes(self, line: str) -> dict[str, str]:
        """Parse a compound attribute string into a dictionary.

        Args:
            line: A string of semicolon-separated style attributes.

        Returns:
            A dictionary of attribute key-value pairs.
        """
        return _expand_font_shorthand(_parse_declarations(line))

    def _applyStyleRules(self, svgNode: Any) -> None:
        """Copy CSS rules and the 'style' attribute onto the node's attributes."""
        if not svgNode.attrib.get("__rules_applied", False):
            # Apply global styles...
            rules_important: set[str] = set()
            if self.css_rules is not None:
                rules_important = svgNode.apply_rules(self.css_rules)
            # ...and locally defined
            if svgNode.attrib.get("style"):
                declarations, important = _parse_declarations_with_importance(
                    svgNode.attrib.get("style")
                )
                attrs = _expand_font_shorthand(declarations)
                for key, val in attrs.items():
                    # an important rule wins over the style attribute, unless
                    # that is important too
                    if key in rules_important and key not in important:
                        continue
                    # lxml nodes cannot accept attributes starting with '-'
                    if key.startswith("--"):
                        svgNode.attrib[_CUSTOM_PROPERTY_PREFIX + key] = val
                    elif not key.startswith("-"):
                        svgNode.attrib[key] = val
                svgNode.attrib["__rules_applied"] = "1"

    def findAttr(self, svgNode: Any, name: str) -> str:
        """Find an attribute value, searching the node and its ancestors.

        The search order is:
        1. The node's own attributes.
        2. The node's 'style' attribute.
        3. The node's parent, recursively.

        Args:
            svgNode: The lxml node to start the search from.
            name: The name of the attribute to find.

        Returns:
            The attribute value, or an empty string if not found.
        """
        self._applyStyleRules(svgNode)

        attr_value: str = svgNode.attrib.get(name, "").strip()
        if "var(" in attr_value.lower():
            # An invalid value is as if it was not set, so the parent's is used
            attr_value = self._substitute_var(svgNode, attr_value) or ""

        if attr_value and attr_value != "inherit":
            return attr_value
        if svgNode.parent is not None:
            return self.findAttr(svgNode.parent, name)
        return ""

    def _custom_property(
        self, svgNode: Any, name: str, depth: int, expansion: _VarExpansion
    ) -> Optional[str]:
        """Return a CSS custom property, such as --color, of a node or its ancestors."""
        node = svgNode
        while node is not None:
            self._applyStyleRules(node)
            value = node.attrib.get(_CUSTOM_PROPERTY_PREFIX + name)
            if value is not None:
                key = (id(node), name)
                if key in expansion.resolved:
                    return expansion.resolved[key]
                # Its own var() are those of the node that declares it
                resolved = self._substitute_var(
                    node, value.strip(), depth + 1, expansion
                )
                if resolved is not None:
                    # Only a value is kept: None can also mean that this expansion
                    # ran out of replacements or depth, which says nothing about
                    # the other elements that reference the property.
                    expansion.resolved[key] = resolved
                return resolved
            node = node.parent
        return None

    def _substitute_var(
        self,
        svgNode: Any,
        value: str,
        depth: int = 0,
        expansion: Optional[_VarExpansion] = None,
    ) -> Optional[str]:
        """Replace the var() of a value, as in fill="var(--fill-0, #171D25)".

        Each var() is replaced by the custom property it names, or else by its
        fallback; the fallback of one whose property is set is not read. Return None
        if the value is invalid: a var() without either, nested too deeply, or
        needing more than _MAX_VAR_REPLACEMENTS replacements or a result longer
        than _MAX_VAR_LENGTH. The expansion, with the replacements still allowed and
        the custom properties already resolved, is shared by all the substitutions
        that one value starts.
        """
        if depth > _MAX_VAR_DEPTH or len(value) > _MAX_VAR_LENGTH:
            return None
        if expansion is None:
            expansion = _VarExpansion()
            expansion.resolved = self._resolved_vars
        lowered = value.lower()
        parts: list[str] = []
        position = length = 0
        while (start := lowered.find("var(", position)) >= 0:
            parts.append(value[position:start])
            length += start - position
            # the closing parenthesis of this var(), and its first comma
            level, comma = 1, -1
            for delimiter in _VAR_DELIMITER_RE.finditer(value, start + 4):
                character = delimiter.group()
                if character == "(":
                    level += 1
                elif character == ")":
                    level -= 1
                    if not level:
                        break
                elif character == "," and level == 1 and comma < 0:
                    comma = delimiter.start()
            else:
                return None
            end = delimiter.start()
            index = end + 1
            name = value[start + 4 : comma if comma >= 0 else end].strip()
            if not _CUSTOM_PROPERTY_NAME_RE.fullmatch(name):
                return None
            expansion.replacements_left -= 1
            if expansion.replacements_left < 0:
                return None
            replacement = self._custom_property(svgNode, name, depth, expansion)
            if replacement is None and comma >= 0:
                replacement = self._substitute_var(
                    svgNode, value[comma + 1 : end], depth + 1, expansion
                )
            if replacement is None:
                return None
            parts.append(replacement)
            length += len(replacement)
            if length > _MAX_VAR_LENGTH:
                return None
            position = index
        parts.append(value[position:])
        result = "".join(parts).strip()
        return result if len(result) <= _MAX_VAR_LENGTH else None

    def getAllAttributes(self, svgNode: Any) -> dict[str, str]:
        """Return a dictionary of all attributes of a node and its ancestors.

        Args:
            svgNode: The lxml node to get attributes from.

        Returns:
            A dictionary of all applicable attributes.
        """
        dict = {}

        if node_name(svgNode.getparent()) == "g":
            dict.update(self.getAllAttributes(svgNode.getparent()))

        style = svgNode.attrib.get("style")
        if style:
            d = self.parseMultiAttributes(style)
            dict.update(d)

        for key, value in svgNode.attrib.items():
            if key != "style":
                dict[key] = value

        return dict

    def id(self, svgAttr: str) -> str:
        """Return the attribute value as is."""
        return svgAttr

    def convertTransform(
        self,
        svgAttr: str,
    ) -> list[tuple[str, Union[float, tuple[float, ...]]]]:
        """Parse a transform attribute string into a list of operations.

        Args:
            svgAttr: The SVG transform attribute string.

        Returns:
            A list of tuples, where each tuple contains the transform
            operation and its arguments.

        Example:
            >>> converter = AttributeConverter()
            >>> converter.convertTransform("scale(2) translate(10,20)")
            [('scale', 2.0), ('translate', (10.0, 20.0))]
        """
        line = svgAttr.strip()

        # The text outside the arguments that were read: the operation names. They are
        # collected in one pass, as rebuilding the whole string for each pair of
        # brackets takes time quadratic in the length of the attribute.
        ops_parts: list[str] = []
        ops_end = 0
        brackets: list[int] = []
        indices: list[Union[float, tuple[float, ...]]] = []
        for i, lin in enumerate(line):
            if lin in "()":
                brackets.append(i)
        # Step in pairs and stop before a final unmatched "(" or ")" so an
        # unbalanced transform (e.g. "scale(2") does not index past the list.
        for i in range(0, len(brackets) - 1, 2):
            bi, bj = brackets[i], brackets[i + 1]
            subline = line[bi + 1 : bj]
            subline = _TRANSFORM_UNIT_RE.sub(_convert_transform_unit, subline)
            subline = subline.strip()
            subline = separate_numbers(subline.replace(",", " "))
            subline = re.sub(r"[ \t\r\n]+", ",", subline)
            try:
                if "," in subline:
                    indices.append(tuple(float(num) for num in subline.split(",")))
                else:
                    indices.append(float(subline))
            except ValueError:
                continue
            ops_parts.append(line[ops_end:bi])
            ops_end = bj + 1
        ops_parts.append(line[ops_end:])
        ops_list: list[str] = " ".join(ops_parts).replace(",", " ").split()

        if len(ops_list) != len(indices):
            logger.warning("Unable to parse transform expression %r", svgAttr)
            return []

        result = []
        for i, op in enumerate(ops_list):
            result.append((op, indices[i]))

        return result


class Svg2RlgAttributeConverter(AttributeConverter):
    """A concrete attribute converter for SVG to ReportLab Graphics."""

    def __init__(
        self,
        color_converter: Optional[Any] = None,
        font_map: Optional[Any] = None,
    ) -> None:
        """Initialize the converter with optional colour- and font-mapping hooks."""
        super().__init__()
        self.color_converter = color_converter or self.identity_color_converter
        self._font_map = font_map or get_global_font_map()
        self._dash_arrays: dict[Any, list[float]] = {}

    @staticmethod
    def identity_color_converter(c: Any) -> Any:
        """A default color converter that returns the color as is."""
        return c

    @staticmethod
    def split_attr_list(attr: str) -> list[str]:
        """Split a string of attributes into a list."""
        return shlex.split(attr.strip().replace(",", " "))

    @staticmethod
    def _split_outside_quotes(attr: str) -> list[str]:
        """Split on commas that are outside quoted strings, respecting escapes."""
        segments = []
        current = []
        quote_char = None
        escaped = False
        for char in attr:
            if escaped:
                current.append(char)
                escaped = False
                continue
            if char == "\\":
                current.append(char)
                escaped = True
                continue
            if quote_char is not None:
                current.append(char)
                if char == quote_char:
                    quote_char = None
                continue
            if char in "\"'":
                quote_char = char
                current.append(char)
                continue
            if char == ",":
                segments.append("".join(current))
                current = []
                continue
            current.append(char)
        segments.append("".join(current))
        return segments

    @staticmethod
    def split_font_family_list(attr: str) -> list[str]:
        """Split an SVG/CSS font-family attribute into family names to try.

        Per CSS, only commas separate family names, so an unquoted name
        containing spaces (e.g. ``Cascadia Code``) is yielded intact first.
        Each space-separated word is also yielded afterwards, preserving the
        previous lookup behaviour as a fallback.
        """
        names = []
        for segment in Svg2RlgAttributeConverter._split_outside_quotes(attr.strip()):
            words = shlex.split(segment.strip())
            if not words:
                continue
            full_name = " ".join(words)
            if full_name not in names:
                names.append(full_name)
            for word in words:
                if word not in names:
                    names.append(word)
        return names

    _ORIGIN_KEYWORDS = {
        "left": "0%",
        "top": "0%",
        "center": "50%",
        "right": "100%",
        "bottom": "100%",
    }

    def getTransform(self, node: Any) -> str:
        """Return the transform of a node, with its transform-origin applied.

        The transform is applied around the origin, as in browsers: the element is
        moved so that the origin is the center of the transform. The origin is in
        the user space of the element, which is the default transform-box of an SVG
        element; with another transform-box the origin is ignored.

        Args:
            node: The NodeTracker object for the SVG node.

        Returns:
            The transform string of the node, which is empty if it has none.
        """
        transform: str = node.getAttribute("transform")
        origin = node.getAttribute("transform-origin")
        if not transform or not origin:
            return transform
        if node.getAttribute("transform-box").strip() not in ("", "view-box"):
            return transform
        position = self._parse_transform_origin(origin)
        if position is None or position == (0, 0):
            return transform
        x, y = position
        return f"translate({x} {y}) {transform} translate({-x} {-y})"

    def _parse_transform_origin(self, origin: str) -> Optional[tuple[float, float]]:
        """Return the x and y of a transform-origin in user units, or None if invalid.

        The keywords and the percentages are of the main box. A third value, the
        z offset, has no effect on a 2D transform and is ignored.
        """
        words = origin.lower().replace(",", " ").split()
        if not 1 <= len(words) <= 3:
            return None
        words = words[:2]
        if len(words) == 1:
            # one value is the horizontal one, unless it is top or bottom
            words = [words[0], "center"]
            if words[0] in ("top", "bottom"):
                words.reverse()
        if words[0] in ("top", "bottom") or words[1] in ("left", "right"):
            words.reverse()
        if words[0] in ("top", "bottom") or words[1] in ("left", "right"):
            return None
        values = []
        for word, name in zip(words, ("x", "y")):
            word = self._ORIGIN_KEYWORDS.get(word, word)
            try:
                value = self.convertLength(word, attr_name=name)
            except ValueError:
                return None
            if isinstance(value, list) or not math.isfinite(value):
                return None
            values.append(value)
        return values[0], values[1]

    def convertLength(
        self,
        svgAttr: str,
        em_base: float = DEFAULT_FONT_SIZE / PX_TO_PT,
        attr_name: Optional[str] = None,
        default: float = 0.0,
    ) -> Union[float, list[float]]:
        """Convert an SVG length string to user units (px).

        Args:
            svgAttr: The SVG length string (e.g., "10px", "5em").
            em_base: The base font size for 'em' units.
            attr_name: The name of the attribute being converted.
            default: The default value to return if the string is empty.

        Returns:
            The length in points as a float, or a list of floats for
            space-separated values.
        """
        text = svgAttr.replace(",", " ").strip()
        if not text:
            return default
        # width="auto", as Figma writes it on <svg>, is the same as no width
        if text.lower() == "auto" and attr_name in ("width", "height"):
            return default
        if " " in text:
            # Multiple length values, returning a list
            items = [
                self.convertLength(
                    val, em_base=em_base, attr_name=attr_name, default=default
                )
                for val in self.split_attr_list(text)
            ]
            result: list[float] = []
            for item in items:
                if isinstance(item, list):
                    result.extend(item)
                else:
                    result.append(item)
            return result

        if text in _FONT_SIZE_KEYWORDS:
            return _FONT_SIZE_KEYWORDS[text]
        if text == "larger":
            return em_base * 1.2
        if text == "smaller":
            return em_base / 1.2

        text = text.lower()  # units are case-insensitive, such as Q and PX
        if text.endswith("%"):
            if self.main_box is None:
                logger.error("Unable to resolve percentage unit without a main box")
                return _parse_number(text[:-1])
            if attr_name is None:
                logger.error(
                    "Unable to resolve percentage unit without knowing the node name"
                )
                return _parse_number(text[:-1])
            if attr_name in ("x", "cx", "x1", "x2", "width", "rx", "dx"):
                full = self.main_box.width
            elif attr_name in ("y", "cy", "y1", "y2", "height", "ry", "dy"):
                full = self.main_box.height
            elif attr_name in ("r", "stroke-width"):
                # the normalized diagonal of the viewport, as the SVG spec says
                full = math.sqrt((self.main_box.width**2 + self.main_box.height**2) / 2)
            else:
                logger.error(
                    "Unable to detect if node %r is width or height", attr_name
                )
                return _parse_number(text[:-1])
            return cast(float, _parse_number(text[:-1]) / 100 * full)
        elif text.endswith("pc"):
            # 1 pc = 12 pt = 16 px user units
            return _parse_number(text[:-2]) * 16
        elif text.endswith("pt"):
            # 1 pt = 1/72 in = 96/72 px user units
            return _parse_number(text[:-2]) * (96 / 72)
        elif text.endswith("rem"):
            return _parse_number(text[:-3]) * self.root_font_size
        elif text.endswith("em"):
            return _parse_number(text[:-2]) * em_base
        elif text.endswith("vmin"):
            if self.main_box is None:
                logger.error("Unable to resolve vmin unit without a main box")
                return default
            return cast(
                float,
                _parse_number(text[:-4])
                / 100
                * min(self.main_box.width, self.main_box.height),
            )
        elif text.endswith("vmax"):
            if self.main_box is None:
                logger.error("Unable to resolve vmax unit without a main box")
                return default
            return cast(
                float,
                _parse_number(text[:-4])
                / 100
                * max(self.main_box.width, self.main_box.height),
            )
        elif text.endswith("vw"):
            if self.main_box is None:
                logger.error("Unable to resolve vw unit without a main box")
                return default
            return cast(float, _parse_number(text[:-2]) / 100 * self.main_box.width)
        elif text.endswith("vh"):
            if self.main_box is None:
                logger.error("Unable to resolve vh unit without a main box")
                return default
            return cast(float, _parse_number(text[:-2]) / 100 * self.main_box.height)
        elif text.endswith("q"):
            # 1q = 0.25 mm
            return cast(
                float, _parse_number(text[:-1]) * toLength("1mm") / (4 * PX_TO_PT)
            )
        elif text.endswith("px"):
            # px are user units (1:1)
            return _parse_number(text[:-2])
        elif text.endswith("ex"):
            # The x-height of the text must be assumed to be 0.5em tall when the
            # text cannot be measured.
            return _parse_number(text[:-2]) * em_base / 2
        elif text.endswith("ch"):
            # The advance measure of the "0" glyph must be assumed to be 0.5em
            # wide when the text cannot be measured.
            return _parse_number(text[:-2]) * em_base / 2

        text = text.strip()
        try:
            # Bare numbers are user units (= px, SVG spec §5.9.2) — return as-is.
            return _parse_number(text)
        except ValueError:
            pass
        # toLength handles mm, cm, in, etc. and returns points; convert to user units.
        return _parse_number(toLength(text) / PX_TO_PT)

    def findFontSize(self, svgNode: Any) -> float:
        """Return the computed font size of a node, in user units.

        Like ``findAttr``, the size is inherited from the ancestors, but
        relative sizes (``%``, ``em``, ``ex``) are resolved against the font
        size of the parent, as CSS specifies, rather than the default size.
        """
        self._applyStyleRules(svgNode)
        value = svgNode.attrib.get("font-size", "").replace("!important", "").strip()
        if svgNode.parent is not None:
            parent_size = self.findFontSize(svgNode.parent)
        else:
            parent_size = DEFAULT_FONT_SIZE / PX_TO_PT  # 16 px default
        if not value or value == "inherit":
            return parent_size
        size: Union[float, list[float]]
        try:
            if value.endswith("%"):
                size = _parse_number(value[:-1]) / 100 * parent_size
            else:
                size = self.convertLength(value, em_base=parent_size)
            if isinstance(size, list) or cast(float, size) < 0:
                # Several numbers or a negative size are invalid in a font-size
                raise ValueError(value)
            return cast(float, size)
        except ValueError:
            # An invalid value is ignored, as in browsers: the size is inherited
            logger.warning("Ignoring invalid font-size %r", value)
            return parent_size

    def convertLengthList(self, svgAttr: str) -> list[Union[float, list[float]]]:
        """Convert a space-separated list of lengths into a list of floats."""
        return [self.convertLength(a) for a in self.split_attr_list(svgAttr)]

    def convertLengthToPt(
        self,
        svgAttr: str,
        em_base: float = DEFAULT_FONT_SIZE / PX_TO_PT,
        attr_name: Optional[str] = None,
        default: float = 0.0,
    ) -> Union[float, list[float]]:
        """Convert an SVG length string to points (user units × PX_TO_PT)."""
        result = self.convertLength(
            svgAttr, em_base=em_base, attr_name=attr_name, default=default
        )
        if isinstance(result, list):
            return [v * PX_TO_PT for v in result]
        return result * PX_TO_PT

    def findOpacity(self, svgNode: Any) -> float:
        """Return the combined 'opacity' of a node and all its ancestors.

        'opacity' is not inherited like 'fill-opacity': each element's value
        applies on top of its parent's, so a shape at 0.5 inside a group at 0.5
        ends up at 0.25.
        """
        opacity = 1.0
        while svgNode is not None:
            self._applyStyleRules(svgNode)
            value = svgNode.attrib.get("opacity", "").strip()
            if value and value != "inherit":
                try:
                    opacity *= self.convertOpacity(value)
                except ValueError:
                    logger.debug("Ignoring invalid opacity: %s", value)
            svgNode = svgNode.parent
        return opacity

    def convertOpacity(self, svgAttr: str) -> float:
        """Convert an opacity string (number or percentage) to a float in [0, 1]."""
        if isinstance(svgAttr, str) and svgAttr.endswith("%"):
            value = _parse_number(svgAttr[:-1]) / 100
        else:
            value = _parse_number(svgAttr)
        return min(max(value, 0.0), 1.0)

    def convertFillRule(self, svgAttr: str) -> int:
        """Convert an SVG fill-rule string to a ReportLab fill rule.

        An unknown keyword is ignored, as in CSS, so the default (non-zero) applies.
        """
        return {
            "nonzero": FILL_NON_ZERO,
            "evenodd": FILL_EVEN_ODD,
        }.get(svgAttr.strip().lower(), FILL_NON_ZERO)

    def convertColor(self, svgAttr: str) -> Any:
        """Convert an SVG color string to a ReportLab color object.

        Args:
            svgAttr: The SVG color string (e.g., "#FF0000", "blue").

        Returns:
            A ReportLab color object, or None if the color is invalid.
        """
        text = svgAttr
        if not text or text.lower() == "none":
            return None

        # Gradient/pattern references are handled at the renderer level.
        if text.startswith("url("):
            return None

        # CSS keywords and function names are case-insensitive: "White", "RGB(...)".
        keyword = text.lower()
        if keyword == "currentcolor":
            return "currentColor"
        if keyword.startswith("light-dark(") and keyword.endswith(")"):
            # CSS Color 5: without a color-scheme, which SVG documents rarely set,
            # light-dark() is its first, light color.
            return self.convertColor(_first_css_argument(text[len("light-dark(") : -1]))
        if len(text) in (7, 9) and text[0] == "#":
            color = colors.HexColor(text, hasAlpha=len(text) == 9)
        elif len(text) == 4 and text[0] == "#":
            color = colors.HexColor("#" + 2 * text[1] + 2 * text[2] + 2 * text[3])
        elif len(text) == 5 and text[0] == "#":
            color = colors.HexColor(
                "#" + 2 * text[1] + 2 * text[2] + 2 * text[3] + 2 * text[4],
                hasAlpha=True,
            )
        elif keyword.startswith(("oklab(", "oklch(")) and keyword.endswith(")"):
            color = _oklab_color(keyword)
        elif keyword.startswith("hwb(") and keyword.endswith(")"):
            color = _hwb_color(keyword)
        else:
            # Should handle pcmyk|cmyk|rgb|hsl values (including 'a' for alpha)
            color = colors.cssParse(
                _legacy_color_function(
                    _HSL_HUE_ANGLE_RE.sub(
                        lambda m: (
                            m[1] + f"{float(m[2]) * _DEGREES_PER_ANGLE_UNIT[m[3]]:g}"
                        ),
                        keyword,
                    )
                )
            )
            if color is None and keyword in _CSS_NAMED_COLORS:
                color = colors.HexColor(_CSS_NAMED_COLORS[keyword])
            if color is None:
                # Test if text is a predefined color constant
                try:
                    color = getattr(colors, keyword).clone()
                except AttributeError:
                    pass
        if color is None:
            logger.warning("Can't handle color: %s", text)
        else:
            return self.color_converter(color)
        return None

    def convertLineJoin(self, svgAttr: str) -> int:
        """Convert an SVG stroke-linejoin string to a ReportLab line join."""
        return {"miter": 0, "round": 1, "bevel": 2}[svgAttr.strip().lower()]

    def convertLineCap(self, svgAttr: str) -> int:
        """Convert an SVG stroke-linecap string to a ReportLab line cap."""
        return {"butt": 0, "round": 1, "square": 2}[svgAttr.strip().lower()]

    def convertDashArray(self, svgAttr: str) -> list[float]:
        """Convert an SVG stroke-dasharray string to a list of dash lengths.

        Returns an empty list (a solid line) for ``none`` and for the values
        the SVG spec calls invalid: an empty list, any negative length, or a
        list that sums to zero. An odd number of values is repeated once to
        make it even, as the spec requires.
        """
        if not svgAttr or svgAttr.strip() in ("none", ""):
            return []
        # A group sets the same list for each of its children, which is the same
        # list for all of them, as it is never changed: a long one is parsed and
        # kept once, not for every shape.
        key = (svgAttr, self.main_box, self.root_font_size)
        cached = self._dash_arrays.get(key)
        if cached is not None:
            return cached
        values = self.convertLengthList(svgAttr)
        # convertLengthList can nest a list when a value itself held a list.
        flat: list[float] = []
        for v in values:
            flat.extend(v if isinstance(v, list) else [v])
        if any(v < 0 for v in flat) or sum(flat) == 0:
            flat = []
        elif len(flat) % 2 == 1:
            flat = flat * 2
        self._dash_arrays[key] = flat
        return flat

    def convertStrokeWidth(self, svgAttr: str) -> Union[float, list[float]]:
        """Convert an SVG stroke-width string to a length."""
        return self.convertLength(svgAttr, attr_name="stroke-width")

    def convertDashOffset(self, svgAttr: str) -> float:
        """Convert an SVG stroke-dashoffset string to a length."""
        offset = self.convertLength(svgAttr, attr_name="stroke-dashoffset")
        if isinstance(offset, list):
            # Several numbers in an offset of one length are invalid
            raise ValueError(svgAttr)
        return offset

    def convertFontFamily(
        self,
        fontAttr: Optional[str],
        weightAttr: str = "normal",
        styleAttr: str = "normal",
    ) -> str:
        """Convert an SVG font-family string to a registered font name.

        Args:
            fontAttr: The SVG font-family attribute string.
            weightAttr: The font-weight attribute string.
            styleAttr: The font-style attribute string.

        Returns:
            The best-matched registered font name.
        """
        if not fontAttr:
            return ""
        # split the fontAttr in actual font family names
        font_names = self.split_font_family_list(fontAttr)

        # As browsers do for a font that has a regular and a bold face only
        weight = weightAttr.strip().lower()
        if weight in ("bolder", "600", "700", "800", "900"):
            face = "bold"
        elif weight in ("lighter", "100", "200", "300", "400", "500"):
            face = "normal"
        else:
            face = weightAttr

        non_exact_matches = []
        for font_name in font_names:
            # A font registered for the weight itself comes first
            registered = self._font_map._is_registered(font_name, weightAttr, styleAttr)
            font_name, exact = self._font_map.find_font(
                font_name, weightAttr if registered else face, styleAttr
            )
            if exact:
                return font_name
            elif font_name:
                non_exact_matches.append(font_name)
        if non_exact_matches:
            return non_exact_matches[0]
        else:
            logger.warning(
                f"Unable to find a suitable font for 'font-family:{fontAttr}', "
                f"weight:{weightAttr}, style:{styleAttr}; "
                "try registering it with register_font()"
            )
            return DEFAULT_FONT_NAME


class NodeTracker(cssselect2.ElementWrapper):
    """A wrapper for lxml nodes to track attribute usage.

    This class wraps an lxml node and keeps a record of which attributes
    have been accessed, which is useful for debugging unused attributes.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the wrapper and the list of accessed attribute names."""
        super().__init__(*args, **kwargs)
        self.usedAttrs: list[str] = []

    def __repr__(self) -> str:
        """Return a debug representation naming the wrapped element."""
        return f"<NodeTracker for node {self.etree_element}>"

    def getAttribute(self, name: str) -> str:
        """Get an attribute value and record that it has been used."""
        if name not in self.usedAttrs:
            self.usedAttrs.append(name)
        return cast(str, self.etree_element.attrib.get(name, ""))

    def __getattr__(self, name: str) -> Any:
        """Forward attribute access to the wrapped lxml node."""
        return getattr(self.etree_element, name)

    def apply_rules(self, rules: Any) -> set[str]:
        """Apply CSS rules to the wrapped node.

        Args:
            rules: A CSSMatcher object containing the styles to apply.

        Returns:
            The names of the properties that an ``!important`` rule has set.
        """
        matches = rules.match(self)
        important: set[str] = set()
        for match in matches:
            _, attr_dict, match_important = match[3]
            for attr, val in attr_dict.items():
                if attr in important and attr not in match_important:
                    continue
                if attr in match_important:
                    important.add(attr)
                if attr.startswith("--"):
                    # lxml nodes cannot accept attributes starting with '-'
                    attr = _CUSTOM_PROPERTY_PREFIX + attr
                try:
                    self.etree_element.attrib[attr] = val
                except ValueError:
                    pass
        # Set marker on the node to not apply rules more than once
        self.etree_element.set("__rules_applied", "1")
        return important


class CircularRefError(Exception):
    """Exception raised for circular references in SVG files."""

    pass


def _clone_cost(element: Any) -> int:
    """Return the cost of cloning an element and its descendants."""
    cost = 0
    for item in element.iter():
        # Text after a child element is the tail of that child, copied with it
        size = len(item.text or "") + len(item.tail or "")
        for name, value in item.attrib.items():
            size += len(name) + len(value)
        cost += 1 + size // USE_CHARS_PER_COST
    return cost


class _UseExpansionCounter:
    """Counts <use> expansions of a document and of the external SVGs it pulls in."""

    def __init__(self) -> None:
        self.count = 0
        self.cloned_elements = 0
        self.exhausted = False
        self.origin_ids = itertools.count()

    def allow_clone(self, element: Any) -> bool:
        """Charge the elements of a <use> target about to be cloned to the budget.

        Returns False, and refuses all later <use> elements too, once the
        budget is spent.
        """
        if self.exhausted:
            # Expansions already under way when the budget ran out.
            return False
        self.cloned_elements += _clone_cost(element)
        if self.cloned_elements > MAX_USE_CLONED_ELEMENTS:
            self.exhausted = True
            logger.error(
                "Too many <use> and <image> expansions (more than %d cloned "
                "elements, counting their attribute sizes), skipping the rest",
                MAX_USE_CLONED_ELEMENTS,
            )
            return False
        return True

    def allow_image(self, element: Any) -> bool:
        """Charge the rendering of the target of an <image> to the budgets.

        The target, an element of the document or an external SVG, is rendered
        once for each <image> that refers to it, as a <use> is. Both budgets are
        shared with the <use> elements.
        """
        if self.exhausted:
            return False
        self.count += 1
        if self.count > MAX_USE_EXPANSIONS:
            if self.count == MAX_USE_EXPANSIONS + 1:
                logger.error(
                    "Too many <use> and <image> expansions (limit is %d), "
                    "skipping the rest",
                    MAX_USE_EXPANSIONS,
                )
            return False
        return self.allow_clone(element)


class ExternalSVG:
    """A class to handle external SVG files referenced via xlink:href."""

    def __init__(
        self,
        path: Union[str, os.PathLike[str]],
        renderer: "SvgRenderer",
    ) -> None:
        """Load and parse an external SVG referenced by the given path."""
        self.root_node = load_svg_file(path)
        self.renderer = SvgRenderer(
            path,
            parent_svgs=renderer._parent_chain + [str(renderer.source_path)],
            external_reference_root=renderer.external_reference_root,
        )
        self.renderer._use_expansions = renderer._use_expansions
        self.rendered = False

    def get_fragment(self, fragment: str) -> Any:
        """Get a defined fragment from the external SVG file.

        Args:
            fragment: The ID of the fragment to retrieve.

        Returns:
            The rendered fragment, or None if not found.
        """
        if not self.rendered:
            self.renderer.render(self.root_node)
            self.rendered = True
        return self.renderer.definitions.get(fragment)


_BEZIER_KAPPA = 0.5523  # cubic bezier constant for circle approximation

# A paint with a fallback: a url() followed by a color or "none"
_URL_FALLBACK_RE = re.compile(
    r"""(url\(\s*(?:"[^"]*"|'[^']*'|[^)"'\s]*)\s*\))\s+(\S.*)""", re.IGNORECASE
)

# Match values: url(#name), url('#name'), url("#name"), url( "#name" )
# The unquoted name ends with a character that is not a space, so that the space
# before the parenthesis is not matched twice, which took quadratic time.
_GRADIENT_URL_RE = re.compile(
    r"""url\(\s*(?:(['"])#([^'"]+)\1|#([^'"]*[^'"\s]))\s*\)"""
)


def _url_fragment(match: "re.Match[str]") -> str:
    """Return the id that a match of _GRADIENT_URL_RE refers to."""
    return cast(str, match.group(2) or match.group(3))


def _shape_to_pdf_path(canvas: Any, shape: Any) -> Any:
    """Convert a ReportLab shape to a PDFPathObject for use as a clip path.

    Handles Path, Rect, Circle, Ellipse, and Polygon; falls back to the
    shape's bounding box for other types.
    """
    if isinstance(canvas, SVGCanvas) and not hasattr(canvas, "beginPath"):
        # SVGCanvas doesn't have function beginPath. It is used here:
        # easy-thumbnails[svg]==2.10.1
        # https://github.com/SmileyChris/easy-thumbnails/blob/2.10.1/easy_thumbnails/VIL/Image.py#L21
        return None
    pdfPath = canvas.beginPath()
    if isinstance(shape, Path):
        draw_funcs = (pdfPath.moveTo, pdfPath.lineTo, pdfPath.curveTo, pdfPath.close)
        _renderPath(shape, draw_funcs)
    elif isinstance(shape, Rect):
        x, y, x2, y2 = shape.getBounds()
        w, h = x2 - x, y2 - y
        rx = min(getattr(shape, "rx", 0) or 0, w / 2)
        ry = min(getattr(shape, "ry", 0) or 0, h / 2)
        k = _BEZIER_KAPPA
        if rx or ry:
            pdfPath.moveTo(x + rx, y)
            pdfPath.lineTo(x + w - rx, y)
            pdfPath.curveTo(
                x + w - rx + rx * k, y, x + w, y + ry - ry * k, x + w, y + ry
            )
            pdfPath.lineTo(x + w, y + h - ry)
            pdfPath.curveTo(
                x + w,
                y + h - ry + ry * k,
                x + w - rx + rx * k,
                y + h,
                x + w - rx,
                y + h,
            )
            pdfPath.lineTo(x + rx, y + h)
            pdfPath.curveTo(
                x + rx - rx * k, y + h, x, y + h - ry + ry * k, x, y + h - ry
            )
            pdfPath.lineTo(x, y + ry)
            pdfPath.curveTo(x, y + ry - ry * k, x + rx - rx * k, y, x + rx, y)
            pdfPath.close()
        else:
            pdfPath.moveTo(x, y)
            pdfPath.lineTo(x + w, y)
            pdfPath.lineTo(x + w, y + h)
            pdfPath.lineTo(x, y + h)
            pdfPath.close()
    elif isinstance(shape, Circle):
        cx, cy, r = shape.cx, shape.cy, shape.r
        k = _BEZIER_KAPPA
        pdfPath.moveTo(cx + r, cy)
        pdfPath.curveTo(cx + r, cy + r * k, cx + r * k, cy + r, cx, cy + r)
        pdfPath.curveTo(cx - r * k, cy + r, cx - r, cy + r * k, cx - r, cy)
        pdfPath.curveTo(cx - r, cy - r * k, cx - r * k, cy - r, cx, cy - r)
        pdfPath.curveTo(cx + r * k, cy - r, cx + r, cy - r * k, cx + r, cy)
        pdfPath.close()
    elif isinstance(shape, Ellipse):
        cx, cy = shape.cx, shape.cy
        rx, ry = shape.rx, shape.ry
        k = _BEZIER_KAPPA
        pdfPath.moveTo(cx + rx, cy)
        pdfPath.curveTo(cx + rx, cy + ry * k, cx + rx * k, cy + ry, cx, cy + ry)
        pdfPath.curveTo(cx - rx * k, cy + ry, cx - rx, cy + ry * k, cx - rx, cy)
        pdfPath.curveTo(cx - rx, cy - ry * k, cx - rx * k, cy - ry, cx, cy - ry)
        pdfPath.curveTo(cx + rx * k, cy - ry, cx + rx, cy - ry * k, cx + rx, cy)
        pdfPath.close()
    elif isinstance(shape, Polygon):
        pts = shape.points
        if len(pts) >= 2:
            pdfPath.moveTo(pts[0], pts[1])
            for i in range(2, len(pts) - 1, 2):
                pdfPath.lineTo(pts[i], pts[i + 1])
            pdfPath.close()
    else:
        try:
            x, y, x2, y2 = shape.getBounds()
            pdfPath.moveTo(x, y)
            pdfPath.lineTo(x2, y)
            pdfPath.lineTo(x2, y2)
            pdfPath.lineTo(x, y2)
            pdfPath.close()
        except Exception:
            logger.debug(
                "Cannot compute bounding box for clip path fallback", exc_info=True
            )
    return pdfPath


def _find_clip_shape(item: Any) -> Optional[Any]:
    """Return the first Path/Rect/Circle/Ellipse/Polygon found in item or its group."""
    if isinstance(item, (Path, Rect, Circle, Ellipse, Polygon)):
        return item
    if isinstance(item, Group):
        for child in item.contents:
            found = _find_clip_shape(child)
            if found is not None:
                return found
    return None


def _default_language() -> str:
    """Return the user's preferred language from the environment.

    Reads the standard locale environment variables and returns a language code
    such as ``en_US`` (or an empty string if none is set). This replaces
    ``locale.getdefaultlocale()``, which is deprecated and removed in Python
    3.15; unlike ``locale.getlocale()`` it reflects the environment without
    requiring a global ``setlocale()`` call.
    """
    for var in ("LC_ALL", "LC_CTYPE", "LANG", "LANGUAGE"):
        value = os.environ.get(var, "")
        if not value or value in ("C", "POSIX"):
            continue
        # LANGUAGE may hold a colon-separated priority list; take the first.
        value = value.split(":")[0]
        # Drop the encoding (".UTF-8") and modifier ("@euro") suffixes.
        return value.split(".")[0].split("@")[0]
    return ""


class LinearGradientShape(DirectDraw):
    """Fills a clipped region with a linear gradient via PDF shading."""

    def __init__(
        self,
        clip_shape: Shape,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        rl_colors: list[colors.Color],
        positions: list[float],
        extend: bool = True,
        transform: Optional[tuple[float, ...]] = None,
        alpha: float = 1.0,
    ) -> None:
        """Store the clip shape, gradient axis, colours and stop positions.

        The axis is in the space that ``transform``, if any, maps to the user space.
        The gradient is painted with the opacity ``alpha``.
        """
        self._clip_shape = clip_shape
        self._x0, self._y0 = x0, y0
        self._x1, self._y1 = x1, y1
        self._rl_colors = rl_colors
        self._positions = positions
        self._extend = extend
        self._transform = transform
        self._alpha = alpha

    def drawDirectly(self, renderer: Any) -> None:
        """Paint the linear gradient into the clipped region on the PDF canvas."""
        canvas = renderer._canvas
        canvas.saveState()
        if pdfPath := _shape_to_pdf_path(canvas, self._clip_shape):
            canvas.clipPath(pdfPath, fill=1, stroke=0)
            if self._transform:
                canvas.transform(*self._transform)
            canvas.setFillAlpha(self._alpha)
            canvas.linearGradient(
                self._x0,
                self._y0,
                self._x1,
                self._y1,
                self._rl_colors,
                self._positions,
                self._extend,
            )
            canvas.restoreState()

    def getBounds(self) -> tuple[float, float, float, float]:
        """Return the bounds of the clipped region this gradient fills."""
        return cast(tuple[float, float, float, float], self._clip_shape.getBounds())


class RadialGradientShape(DirectDraw):
    """Fills a clipped region with a radial gradient via PDF shading."""

    def __init__(
        self,
        clip_shape: Shape,
        cx: float,
        cy: float,
        r: float,
        rl_colors: list[colors.Color],
        positions: list[float],
        extend: bool = True,
        transform: Optional[tuple[float, ...]] = None,
        alpha: float = 1.0,
    ) -> None:
        """Store the clip shape, centre, radius, colours and stop positions.

        The centre is in the space that ``transform``, if any, maps to the user
        space. The gradient is painted with the opacity ``alpha``.
        """
        self._clip_shape = clip_shape
        self._cx, self._cy, self._r = cx, cy, r
        self._rl_colors = rl_colors
        self._positions = positions
        self._extend = extend
        self._transform = transform
        self._alpha = alpha

    def drawDirectly(self, renderer: Any) -> None:
        """Paint the radial gradient into the clipped region on the PDF canvas."""
        canvas = renderer._canvas
        canvas.saveState()
        if pdfPath := _shape_to_pdf_path(canvas, self._clip_shape):
            canvas.clipPath(pdfPath, fill=1, stroke=0)
            if self._transform:
                canvas.transform(*self._transform)
            canvas.setFillAlpha(self._alpha)
            canvas.radialGradient(
                self._cx,
                self._cy,
                self._r,
                self._rl_colors,
                self._positions,
                self._extend,
            )
            canvas.restoreState()

    def getBounds(self) -> tuple[float, float, float, float]:
        """Return the bounds of the clipped region this gradient fills."""
        return cast(tuple[float, float, float, float], self._clip_shape.getBounds())


# ## the main meat ###


class SvgRenderer:
    """A class to render an SVG file into a ReportLab Drawing.

    This class walks the SVG DOM and converts SVG elements into their
    corresponding ReportLab Graphics objects.
    """

    def __init__(
        self,
        path: SVGSource,
        color_converter: Optional[Any] = None,
        parent_svgs: Optional[list[str]] = None,
        font_map: Optional[Any] = None,
        external_reference_root: Optional[str] = None,
    ) -> None:
        """Initialize the renderer for the given SVG source and converters."""
        self.source_path: SVGSource = path
        # Optional trusted root for resolving external <image>/<use> references.
        # When set, references resolving outside it are refused; recommended when
        # rendering SVGs from an untrusted source. See xlink_href_target().
        self.external_reference_root: Optional[str] = external_reference_root
        self._parent_chain: list[str] = parent_svgs or []  # To detect circular refs.
        self.attrConverter = Svg2RlgAttributeConverter(
            color_converter=color_converter, font_map=font_map
        )
        self.shape_converter = Svg2RlgShapeConverter(path, self.attrConverter)
        self.handled_shapes = self.shape_converter.get_handled_shapes()
        self.definitions: dict[str, Any] = {}
        # Shapes such as <textPath> refer to other nodes by their ID.
        self.shape_converter.definitions = self.definitions
        self.gradient_defs: dict[str, _GradientDef] = {}
        # the gradients with the values of the gradients they refer to, by id
        self._merged_gradients: dict[str, Optional[_GradientDef]] = {}
        self.waiting_use_nodes: dict[str, list[tuple[NodeTracker, Optional[Group]]]] = (
            defaultdict(list)
        )
        self._external_svgs: dict[str, ExternalSVG] = {}
        # whether the image file at a path can be read, by path
        self._checked_images: dict[str, bool] = {}
        self._use_expansions = _UseExpansionCounter()
        self._clip_paths: dict[tuple[str, int], Optional[Any]] = {}
        # the ids of the <clipPath> being built, and how many links deep the build is
        self._clip_paths_building: set[str] = set()
        self._clip_chain_depth = 0
        self._use_stack: list[str] = []  # Targets being expanded, to detect cycles.
        self.attrConverter.css_rules = CSSMatcher()

    def _set_root_font_size(self, root_node: Any) -> None:
        """Resolve and store the root font-size, used to convert rem units."""
        fs_str = self.attrConverter.findAttr(root_node, "font-size")
        if fs_str:
            try:
                fs_px = self.attrConverter.convertLength(fs_str)
            except ValueError:
                logger.warning("Ignoring invalid font-size %r", fs_str)
                return
            if isinstance(fs_px, list):
                logger.warning("Ignoring invalid font-size %r", fs_str)
                return
            if fs_px < 0:
                logger.warning("Ignoring invalid font-size %r", fs_str)
                return
            if fs_px:
                self.attrConverter.root_font_size = float(fs_px)

    def _warn_old_inkscape(self, svg_node: Any) -> None:
        """Log a warning if the SVG was produced by an outdated Inkscape."""
        inkscape_version = svg_node.get(f"{{{INKSCAPE_NS}}}version", "")
        if not inkscape_version:
            return
        version_str = inkscape_version.split()[0]
        try:
            parts = tuple(int(x) for x in version_str.split(".")[:2])
        except ValueError:
            return
        if parts < (0, 92):
            logger.warning(
                "This SVG was created with Inkscape %s (pre-0.92, 90 dpi). "
                "Coordinates assume 90 dpi instead of the standard 96 dpi, "
                "so the output may be ~6.7%% too large. "
                "Re-save with Inkscape ≥0.92 to fix.",
                version_str,
            )

    def render(self, svg_node: Any) -> Drawing:
        """Render an SVG node into a ReportLab Drawing.

        Args:
            svg_node: The root lxml node of the SVG document.

        Returns:
            A ReportLab Drawing object representing the SVG.
        """
        self.attrConverter._resolved_vars.clear()
        node = NodeTracker.from_xml_root(svg_node)
        self._warn_old_inkscape(svg_node)
        # The rules of a <style> apply to the root <svg> too, which is read for the
        # font size: the rules are applied to a node when it is first read
        self._add_style_rules(node)
        self._set_root_font_size(node)
        view_box = self.get_box(node, default_box=True)
        # Knowing the main box is useful for percentage units
        self.attrConverter.set_box(view_box)

        main_group = self.renderSvg(node, outermost=True)
        self.attrConverter._resolved_vars.clear()
        for xlink in self.waiting_use_nodes.keys():
            logger.debug("Ignoring unavailable object width ID %r.", xlink)

        self._empty_non_invertible_groups(main_group)
        main_group.translate(0 - view_box.x, -view_box.height - view_box.y)

        width, height = self.shape_converter.convert_length_attrs(
            svg_node, "width", "height", defaults=(view_box.width, view_box.height)
        )
        drawing = Drawing(width * PX_TO_PT, height * PX_TO_PT)
        drawing.add(main_group)
        return drawing

    @staticmethod
    def _empty_non_invertible_groups(root: Group) -> None:
        """Remove the content of the groups with a transform like ``scale(0)``.

        An element with such a transform is not rendered, and ReportLab raises
        ZeroDivisionError when it inverts the matrix while drawing.
        """
        pending = [root]
        while pending:
            group = pending.pop()
            a, b, c, d = group.transform[:4]
            if a * d - b * c == 0:
                group.contents = []
                group.transform = (1, 0, 0, 1, 0, 0)
            pending.extend(item for item in group.contents if isinstance(item, Group))

    def renderNode(self, node: NodeTracker, parent: Optional[Group] = None) -> None:
        """Render a single SVG node and add it to a parent group.

        Args:
            node: The NodeTracker object for the SVG node.
            parent: The parent ReportLab Group to add the rendered object to.
        """
        if parent is None:
            return
        nid = node.getAttribute("id")
        ignored = False
        item = None
        name = node_name(node)

        # A <clipPath> is not clipped here: its clip-path is read when an element
        # that refers to it is clipped, once all the ids are known.
        clipping = None if name == "clipPath" else self.get_clippath(node)
        if name == "svg":
            item = self.renderSvg(node)
            parent.add(item)
        elif name == "defs":
            ignored = True  # defs are handled in the initial rendering phase.
        elif name == "a":
            item = self.renderA(node)
            parent.add(item)
        elif name == "g":
            display = self.get_display(node)
            item = self.renderG(node, clipping=clipping)
            if display != "none":
                parent.add(item)
        elif name == "style":
            self.renderStyle(node)
        elif name == "symbol":
            item = self.renderSymbol(node)
            # First time the symbol node is rendered, it should not be part of a group.
            # It is only rendered to be part of definitions.
            if node.attrib.get("_rendered"):
                parent.add(item)
            else:
                node.set("_rendered", "1")
        elif name == "use":
            item = self.renderUse(node, clipping=clipping)
            parent.add(item)
        elif name == "switch":
            item = self.renderSwitch(node, clipping=clipping)
            if item is not None:
                parent.add(item)
        elif name == "clipPath":
            item = self.renderG(node)
        elif name in ("linearGradient", "radialGradient"):
            self.renderGradient(node)
            ignored = True
        elif name in self.handled_shapes:
            if name == "image":
                # We resolve the image target at renderer level because it can point
                # to another SVG file or node which has to be rendered too.
                target = self.xlink_href_target(node)
                if target is None or target is DELAYED:
                    # Not resolved, or a fragment that is not defined yet
                    return
                elif isinstance(target, tuple):
                    # This is SVG content needed to be rendered
                    gr = Group()
                    renderer, img_node = target
                    # The target is rendered each time it is referred to, as the
                    # target of a <use>: skip a cycle, and stop at the budgets
                    origin = self._use_origin(img_node.etree_element)
                    if img_node.etree_element is node.etree_element or (
                        origin in self._use_stack
                    ):
                        logger.error("Circular <image> reference detected, skipping.")
                        return
                    if not self._use_expansions.allow_image(img_node.etree_element):
                        return
                    self._use_stack.append(origin)
                    try:
                        if node_name(img_node) == "svg":
                            self._render_svg_in_image(node, renderer, img_node, gr)
                        else:
                            renderer.renderNode(img_node, parent=gr)
                    finally:
                        self._use_stack.pop()
                    self.apply_node_attr_to_group(node, gr)
                    parent.add(gr)
                    return
                else:
                    # Attaching target to node, so we can get it back in convertImage
                    node._resolved_target = target

            item = self.shape_converter.convertShape(name, node, clipping)
            display = self.get_display(node)
            visibility = self.attrConverter.findAttr(node, "visibility")
            if item and display != "none" and visibility not in ("hidden", "collapse"):
                fill_val = self.attrConverter.findAttr(node, "fill")
                m = None
                if fill_val:
                    fill_val = fill_val.strip()
                    # the reference can be followed by a fallback color
                    fallback = _URL_FALLBACK_RE.match(fill_val)
                    reference = fallback.group(1) if fallback else fill_val
                    m = _GRADIENT_URL_RE.fullmatch(reference)
                self._apply_solid_stroke(node, item)
                if m:
                    grad_id = _url_fragment(m)
                    grad_def = self._resolve_gradient(grad_id)
                    if grad_def is not None:
                        # the gradient replaces a fallback color
                        _clear_fill(item)
                        item = self._apply_gradient_fill(item, grad_def)
                elif _stroke_is_under_fill(
                    self.attrConverter.findAttr(node, "paint-order")
                ):
                    item = _stroke_under_fill(item)
                parent.add(item)
        else:
            ignored = True
            logger.debug("Ignoring node: %s", name)

        if not ignored:
            if nid and item:
                self.definitions[nid] = node
                # preserve id to keep track of svg objects
                # and simplify further analyses of generated document
                item.setProperties({"svgid": nid})
                # labels are used in inkscape to name specific groups as layers
                # preserving them simplify extraction of feature from the generated
                # document
                label_attrs = [v for k, v in node.attrib.items() if "label" in k]
                if len(label_attrs) == 1:
                    (label,) = label_attrs
                    item.setProperties({"label": label})
            if nid in self.waiting_use_nodes.keys():
                to_render = self.waiting_use_nodes.pop(nid)
                for use_node, group in to_render:
                    self.renderUse(use_node, group=group)
            self.print_unused_attributes(node)

    def renderGradient(self, node: NodeTracker) -> None:
        """Parse a <linearGradient> or <radialGradient> element and store it."""
        grad_id = node.attrib.get("id")
        if not grad_id:
            return
        grad_type = node_name(node)  # "linearGradient" or "radialGradient"

        def _float_attr(attr: str) -> Optional[float]:
            """Return a gradient geometry attribute as a float; percent as a fraction.

            None if the element does not set it: the gradient it refers to by href
            can, and else the default is used when the gradient is painted.
            """
            raw = node.attrib.get(attr, "").strip()
            try:
                return (
                    _parse_number(raw[:-1]) / 100.0
                    if raw.endswith("%")
                    else _parse_number(raw)
                )
            except ValueError:
                return None

        href = _href_of(node)
        href_id = href.lstrip("#") if href.startswith("#") else None

        # Collect stop elements (direct children with tag "stop")
        stops: list[GradientStop] = []
        for child in node:
            child_name = node_name(child)
            if child_name != "stop":
                continue
            raw_offset = child.attrib.get("offset", "0").strip()
            if raw_offset.endswith("%"):
                try:
                    offset = _parse_number(raw_offset[:-1]) / 100.0
                except ValueError:
                    offset = 0.0
            else:
                try:
                    offset = _parse_number(raw_offset)
                except ValueError:
                    offset = 0.0
            # The offset is from 0 to 1, and never less than the one before it
            offset = min(max(offset, stops[-1][0] if stops else 0.0), 1.0)

            # stop-color and stop-opacity can be in style, in a CSS rule (the classes
            # of Illustrator's exports) or as direct attrs; they are not inherited
            self.attrConverter._applyStyleRules(child)
            style_str = child.attrib.get("style", "")
            style_attrs: dict[str, Any] = {}
            if style_str:
                style_attrs = self.attrConverter.parseMultiAttributes(style_str)

            stop_color_str = style_attrs.get(
                "stop-color", child.attrib.get("stop-color", "black")
            )
            stop_opacity_str = style_attrs.get(
                "stop-opacity", child.attrib.get("stop-opacity", "1")
            )
            # A var() that has no value makes the value invalid: it is as if the
            # property was not set
            if "var(" in stop_color_str.lower():
                stop_color_str = (
                    self.attrConverter._substitute_var(child, stop_color_str.strip())
                    or "black"
                )
            if "var(" in stop_opacity_str.lower():
                stop_opacity_str = (
                    self.attrConverter._substitute_var(child, stop_opacity_str.strip())
                    or "1"
                )
            try:
                opacity = self.attrConverter.convertOpacity(
                    _without_important(stop_opacity_str)
                )
            except (ValueError, TypeError):
                opacity = 1.0

            rl_color = self.attrConverter.convertColor(stop_color_str)
            if rl_color == "currentColor":
                # the color property of the stop, inherited from its ancestors
                rl_color = self.attrConverter.convertColor(
                    _without_important(self.attrConverter.findAttr(child, "color"))
                )
            if not isinstance(rl_color, colors.Color):
                rl_color = colors.black
            rl_color = rl_color.clone()
            rl_color.alpha = opacity
            stops.append((offset, rl_color))

        grad_def: _GradientDef = {
            "type": "linear" if grad_type == "linearGradient" else "radial",
            "stops": stops,
            "href": href_id,
        }

        if "gradientUnits" in node.attrib:
            grad_def["gradientUnits"] = node.attrib["gradientUnits"]
        if "gradientTransform" in node.attrib:
            grad_def["gradientTransform"] = node.attrib["gradientTransform"]
        if "spreadMethod" in node.attrib:
            grad_def["spreadMethod"] = node.attrib["spreadMethod"]
        names = (
            ("x1", "y1", "x2", "y2")
            if grad_type == "linearGradient"
            else ("cx", "cy", "r", "fx", "fy")
        )
        percents: dict[str, float] = {}
        for name in names:
            value = _float_attr(name)
            if value is not None:
                grad_def[name] = value  # type: ignore[literal-required]
                if node.attrib[name].strip().endswith("%"):
                    percents[name] = value
        grad_def["percents"] = percents

        self.gradient_defs[grad_id] = grad_def
        self._merged_gradients.clear()

    def _apply_solid_stroke(self, node: NodeTracker, item: Any) -> None:
        """Paint the stroke of a shape that refers to a gradient with one stop.

        Such a gradient is its solid color (SVG 1.1 §13.2.4); Inkscape writes its
        swatches like this. ReportLab cannot stroke with a real gradient.
        """
        value = _without_important(self.attrConverter.findAttr(node, "stroke"))
        fallback = _URL_FALLBACK_RE.match(value)
        match = _GRADIENT_URL_RE.fullmatch(fallback.group(1) if fallback else value)
        if not match:
            return
        grad_def = self._resolve_gradient(_url_fragment(match))
        if grad_def is None:
            return
        stops = grad_def.get("stops", [])
        if len(stops) == 1:
            _set_stroke(item, stops[0][1])

    def _resolve_gradient(self, grad_id: str) -> Optional[_GradientDef]:
        """Return a fully resolved gradient dict, following xlink:href chains."""
        if grad_id not in self._merged_gradients:
            self._merged_gradients[grad_id] = self._merge_gradient(grad_id)
        result = self._merged_gradients[grad_id]
        if result is not None and result.get("gradientUnits") == "userSpaceOnUse":
            result = self._percents_of_viewport(result)
        return result

    def _merge_gradient(self, grad_id: str) -> Optional[_GradientDef]:
        """Return a gradient with the values of the gradients it refers to."""
        visited: set[str] = set()
        result = self.gradient_defs.get(grad_id)
        while result is not None:
            href = result.get("href")
            if not href or href in visited:
                break
            if len(visited) >= MAX_GRADIENT_CHAIN:
                logger.warning(
                    "Ignoring the links of the gradient with id %s past %d: a chain "
                    "of gradients is followed up to that many links",
                    grad_id,
                    MAX_GRADIENT_CHAIN,
                )
                break
            parent = self.gradient_defs.get(href)
            if parent is None:
                break
            visited.add(href)
            # Merge: current overrides parent for all keys except missing stops.
            # The merge is by dynamic key, so build a plain dict and cast back.
            merged: dict[str, Any] = dict(parent)
            for k, v in result.items():
                if k == "stops" and not v:
                    continue  # inherit parent's stops
                merged[k] = v
            # A value that the element sets is a percentage only if it wrote one
            merged["percents"] = {
                name: fraction
                for name, fraction in {
                    **parent.get("percents", {}),
                    **result.get("percents", {}),
                }.items()
                if name not in result or name in result.get("percents", {})
            }
            # The gradient that refers to the next one is the parent now
            merged["href"] = parent.get("href")
            result = cast(_GradientDef, merged)
        return result

    def _percents_of_viewport(self, grad_def: _GradientDef) -> _GradientDef:
        """Return the gradient with the percentages of its geometry in user units.

        In user space a percentage is of the viewport: of its width for x, of its
        height for y and of the normalized diagonal for a radius.
        """
        main_box = self.attrConverter.main_box
        percents = grad_def.get("percents")
        if main_box is None or not percents:
            return grad_def
        resolved: dict[str, Any] = dict(grad_def)
        for name, fraction in percents.items():
            if name in ("x1", "x2", "cx", "fx"):
                resolved[name] = fraction * main_box.width
            elif name in ("y1", "y2", "cy", "fy"):
                resolved[name] = fraction * main_box.height
            else:
                resolved[name] = (
                    fraction
                    * math.hypot(main_box.width, main_box.height)
                    / math.sqrt(2)
                )
        return cast(_GradientDef, resolved)

    def _apply_gradient_fill(self, item: Any, grad_def: _GradientDef) -> Any:
        """Wrap a shape in a Group that paints the gradient fill then the stroke."""
        clip_shape = _find_clip_shape(item)
        if clip_shape is None:
            return item

        stops = grad_def.get("stops", [])
        if not stops:
            return item

        # The fill-opacity and the opacity of the shape
        alpha = getattr(clip_shape, "fillOpacity", None)
        alpha = 1.0 if alpha is None else alpha
        positions = [s[0] for s in stops]
        rl_colors = [s[1] for s in stops]
        spread = grad_def.get("spreadMethod", "pad").strip()
        # The most periods, and the most stops in all of them, laid out for
        # spreadMethod reflect or repeat; every shape gets its own copy of the stops
        max_periods = 200
        max_stops = 10_000

        def repeat_stops(first: int, last: int) -> None:
            """Lay the stops over the periods first to last, one after the other.

            The positions are from 0 to 1 over all the periods; every other period
            is the stops in reverse order, with reflect.
            """
            nonlocal positions, rl_colors
            new_positions: list[float] = []
            new_colors: list[colors.Color] = []
            for period in range(first, last):
                pairs = list(zip(positions, rl_colors))
                if spread == "reflect" and period % 2:
                    pairs = [(1.0 - p, c) for p, c in reversed(pairs)]
                for position, color in pairs:
                    new_positions.append((period - first + position) / (last - first))
                    new_colors.append(color)
            positions, rl_colors = new_positions, new_colors

        grad_units = grad_def.get("gradientUnits", "objectBoundingBox")

        if grad_units == "objectBoundingBox":
            try:
                bx0, by0, bx1, by1 = clip_shape.getBounds()
            except Exception:
                logger.debug("Cannot compute bounding box for gradient", exc_info=True)
                return item
            bbox_w = bx1 - bx0
            bbox_h = by1 - by0
        else:
            bx0 = by0 = bbox_w = bbox_h = 0.0  # unused for userSpaceOnUse

        # With gradientTransform, the gradient is painted in its own space and the
        # matrix (with the one of the bounding box) maps it to the user space
        matrix: Optional[tuple[float, ...]] = None
        if transform := grad_def.get("gradientTransform"):
            holder = Group()
            self.shape_converter.applyTransformOnGroup(transform, holder)
            matrix = holder.transform
            if grad_units == "objectBoundingBox":
                matrix = mmult((bbox_w, 0, 0, bbox_h, bx0, by0), matrix)
            if matrix[0] * matrix[3] - matrix[1] * matrix[2] == 0:
                # A matrix that cannot be inverted paints nothing, as in browsers
                return item
        elif (
            grad_units == "objectBoundingBox"
            and bbox_w > 0
            and bbox_h > 0
            and bbox_w != bbox_h
            and (
                grad_def["type"] == "radial"
                or (
                    grad_def.get("x1", 0.0) != grad_def.get("x2", 1.0)
                    and grad_def.get("y1", 0.0) != grad_def.get("y2", 0.0)
                )
            )
        ):
            # The gradient is in the space of the bounding box, which stretches it
            # with the box: a radial gradient is an ellipse, and the lines of equal
            # color of a slanted linear one are not perpendicular to its axis
            matrix = (bbox_w, 0, 0, bbox_h, bx0, by0)

        def shape_corners() -> list[tuple[float, float]]:
            """The corners of the bounds of the shape, in the space of the gradient."""
            sx0, sy0, sx1, sy1 = clip_shape.getBounds()
            corners = [(x, y) for x in (sx0, sx1) for y in (sy0, sy1)]
            if matrix is None:
                return corners
            a, b, c, d, e, f = matrix
            det = a * d - b * c
            return [
                ((d * (x - e) - c * (y - f)) / det, (a * (y - f) - b * (x - e)) / det)
                for x, y in corners
            ]

        if grad_def["type"] == "linear":
            x1, y1 = grad_def.get("x1", 0.0), grad_def.get("y1", 0.0)
            x2, y2 = grad_def.get("x2", 1.0), grad_def.get("y2", 0.0)
            if (x1, y1) == (x2, y2):
                # The axis has no length: the shape is the color of the last stop
                clip_shape.fillColor = rl_colors[-1]
                return item
            if grad_units == "objectBoundingBox" and matrix is None:
                x1 = bx0 + x1 * bbox_w
                y1 = by0 + y1 * bbox_h
                x2 = bx0 + x2 * bbox_w
                y2 = by0 + y2 * bbox_h
            if spread in ("reflect", "repeat"):
                # The gradient goes on past its ends: lay the periods it needs to
                # cover the shape one after the other, then pad what is left
                dx, dy = x2 - x1, y2 - y1
                length2 = dx * dx + dy * dy
                if length2 > 0:
                    ts = [
                        ((x - x1) * dx + (y - y1) * dy) / length2
                        for x, y in shape_corners()
                    ]
                    first, last = math.floor(min(ts)), math.ceil(max(ts))
                    periods = last - first
                    if (
                        (first, last) != (0, 1)
                        and periods <= max_periods
                        and len(positions) * periods <= max_stops
                    ):
                        repeat_stops(first, last)
                        x1, y1, x2, y2 = (
                            x1 + first * dx,
                            y1 + first * dy,
                            x1 + last * dx,
                            y1 + last * dy,
                        )
            grad_shape: DirectDraw = LinearGradientShape(
                clip_shape,
                x1,
                y1,
                x2,
                y2,
                rl_colors,
                positions,
                transform=matrix,
                alpha=alpha,
            )
        else:
            cx = grad_def.get("cx", 0.5)
            cy = grad_def.get("cy", 0.5)
            r = grad_def.get("r", 0.5)
            if r <= 0:
                # The radius is nothing: the shape is the color of the last stop
                clip_shape.fillColor = rl_colors[-1]
                return item
            if grad_units == "objectBoundingBox" and matrix is None:
                cx = bx0 + cx * bbox_w
                cy = by0 + cy * bbox_h
                r = r * (bbox_w + bbox_h) / 2.0
            if spread in ("reflect", "repeat") and r > 0:
                far = max(math.hypot(x - cx, y - cy) for x, y in shape_corners())
                last = math.ceil(far / r)
                if 1 < last <= max_periods and len(positions) * last <= max_stops:
                    repeat_stops(0, last)
                    r *= last
            grad_shape = RadialGradientShape(
                clip_shape,
                cx,
                cy,
                r,
                rl_colors,
                positions,
                transform=matrix,
                alpha=alpha,
            )

        group = Group()
        group.add(grad_shape)
        group.add(item)
        return group

    def get_display(self, node: NodeTracker) -> str:
        """Return the effective 'display' value of a node.

        The value may be set either as a presentation attribute
        (``display="none"``) or inside the ``style`` attribute
        (``style="display:none"``); both forms are equivalent in SVG.

        Args:
            node: The NodeTracker object for the SVG node.

        Returns:
            The display value, or an empty string if it is not set.
        """
        return _display_of(node, self.attrConverter)

    def _is_shape_in_error(self, node: NodeTracker) -> bool:
        """Tell whether a node is a shape that is not drawn because of an error."""
        name = node_name(node)
        if name == "path":
            return not _starts_with_moveto(node.getAttribute("d") or "")
        if name in ("rect", "circle", "ellipse"):
            return self.shape_converter.convertShape(name, node) is None
        return False

    def _is_hidden_in_clip_path(self, node: NodeTracker) -> bool:
        """Tell whether a child of a <clipPath> is hidden, so it adds nothing."""
        if self.get_display(node) == "none":
            return True
        visibility = self.attrConverter.findAttr(node, "visibility")
        return visibility.strip() in ("hidden", "collapse")

    def get_clippath(self, node: NodeTracker) -> Optional[Any]:
        """Get the clipping path object referenced by a node's 'clip-path' attribute.

        Args:
            node: The NodeTracker object for the SVG node.

        Returns:
            A ClippingPath object, or None if no valid clipping path is found.
        """

        has_zero_area = False

        def find_shapes_from_group(
            group: Any,
            shapes: list[Path],
            clip_rule: int,
        ) -> None:
            """Recursively find drawable shapes found within a group."""
            nonlocal has_zero_area
            # A filled <polyline> is converted to a polygon plus the polyline itself,
            # and only that polyline is skipped, as the polygon is already used.
            polygons = [
                list(s.points) for s in group.contents if isinstance(s, Polygon)
            ]
            for elem in group.contents:
                if isinstance(elem, Group):
                    find_shapes_from_group(elem, shapes, clip_rule)
                elif isinstance(elem, SolidShape) or (
                    isinstance(elem, PolyLine) and list(elem.points) not in polygons
                ):
                    result = self.shape_converter.shapeToPath(elem, group.transform)
                    if result:
                        result.fillMode = clip_rule
                        shapes.append(result)
                    else:
                        logger.error(
                            "Unsupported shape type %s for clipping",
                            elem.__class__.__name__,
                        )
                elif isinstance(elem, Line):
                    has_zero_area = True

        def find_shapes_from_node(node: Any, shapes: list[Path]) -> None:
            """Find the shapes from the node."""
            nonlocal has_zero_area
            for child in node.iter_children():
                if self._is_hidden_in_clip_path(child):
                    continue
                # Normally the fill-rule is used for the reportlab fillMode,
                # but clip-rule is used instead when clipping.
                clip_rule_value = self.attrConverter.findAttr(child, "clip-rule")
                clip_rule = FILL_NON_ZERO
                if clip_rule_value:
                    clip_rule_value = (
                        clip_rule_value.replace("!important", "").strip().lower()
                    )
                    if clip_rule_value == "evenodd":
                        clip_rule = FILL_EVEN_ODD

                child_name = node_name(child)
                valid_nodes = [
                    "path",
                    "rect",
                    "circle",
                    "ellipse",
                    "polygon",
                    "polyline",
                ]
                if child_name in valid_nodes:
                    item = self.shape_converter.convertShape(child_name, child)
                    if item is None:
                        continue

                    # The transform will be applied in the get_shape_from_group
                    if isinstance(item, Group):
                        find_shapes_from_group(item, shapes, clip_rule)
                    else:
                        result = self.shape_converter.shapeToPath(item, None)
                        if result:
                            result.fillMode = clip_rule
                            shapes.append(result)
                        else:
                            logger.error(
                                "Unsupported shape type %s for clipping",
                                item.__class__.__name__,
                            )

                elif child_name == "line":
                    has_zero_area = True
                elif child_name == "use":
                    # The clip-rule on the referenced element isn't handled yet.
                    grp = self.renderUse(child)
                    find_shapes_from_group(grp, shapes, clip_rule)
                else:
                    find_shapes_from_node(child, shapes)

        # clip-path is not inherited, so only look at the node itself, with its
        # style attribute and the CSS rules that apply to it.
        self.attrConverter._applyStyleRules(node)
        clip_path = node.getAttribute("clip-path")
        if not clip_path:
            return None
        m = _GRADIENT_URL_RE.fullmatch(clip_path.strip())
        if not m:
            return None
        ref = _url_fragment(m)
        if ref not in self.definitions:
            logger.warning("Unable to find a clipping path with id %s", ref)
            return None
        if ref in self._clip_paths_building:
            # A <clipPath> that refers to itself, directly or not, meets itself
            # while it is built and has no clipping path of the clip-path attribute
            return None
        if self._clip_chain_depth >= MAX_CLIP_PATH_CHAIN:
            logger.warning(
                "Ignoring the clipping path with id %s: a chain of clip-path is "
                "followed up to %d links",
                ref,
                MAX_CLIP_PATH_CHAIN,
            )
            return None

        # The clipping path depends only on the <clipPath> and on how many links of
        # a chain come before it, not on the element that refers to it, so it is
        # built once per id and depth. Rebuilding it for every reference made the
        # cost grow with the number of references.
        key = (ref, self._clip_chain_depth)
        if key not in self._clip_paths:
            self._clip_paths_building.add(ref)
            try:
                self._clip_paths[key] = self._build_clippath(
                    ref, find_shapes_from_node, lambda: has_zero_area
                )
            finally:
                self._clip_paths_building.discard(ref)
        template = self._clip_paths[key]
        if template is None:
            return None
        return type(template)(copy_from=template)

    def _build_clippath(
        self,
        ref: str,
        find_shapes_from_node: Any,
        has_zero_area: Callable[[], bool],
    ) -> Optional[Any]:
        """Build the clipping path of the <clipPath> with the given id.

        Args:
            ref: The id of the <clipPath>.
            find_shapes_from_node: The function collecting the shapes of a node.
            has_zero_area: Tells whether a shape without area (a <line>) was found.

        Returns:
            A ClippingPath, or None if the <clipPath> has no usable shape.
        """
        found_shapes: list[Path] = []
        find_shapes_from_node(self.definitions[ref], found_shapes)
        if not found_shapes:
            if has_zero_area() or all(
                self._is_shape_in_error(child) or self._is_hidden_in_clip_path(child)
                for child in self.definitions[ref].iter_children()
            ):
                # A <clipPath> without any shape or area (empty, lines only, or
                # only shapes hidden or in error) clips everything away. ReportLab
                # ignores a clipping path without points, so use one without area.
                nothing = ClippingPath()
                nothing.moveTo(0, 0)
                nothing.closePath()
                return nothing
            return None

        combined_shape = found_shapes[0]
        # Extend in place: rebuilding the lists for every shape made this loop
        # quadratic in the number of shapes.
        for other in found_shapes[1:]:
            combined_shape.points.extend(other.points)
            combined_shape.operators.extend(other.operators)

            if combined_shape.fillMode != other.fillMode:
                logger.warning(
                    "Mixed clip-rule shapes within a single clip path is not supported."
                )

        clip_class = (
            _BoundingBoxClippingPath
            if self.definitions[ref].attrib.get("clipPathUnits", "").strip()
            == "objectBoundingBox"
            else ClippingPath
        )
        clip = clip_class(copy_from=combined_shape)
        transform = self.definitions[ref].getAttribute("transform")
        if transform:
            group = Group()
            self.shape_converter.applyTransformOnGroup(transform, group)
            if isinstance(clip, _BoundingBoxClippingPath):
                clip._matrix = group.transform
            else:
                clip.points = _transform_points(clip.points, group.transform)
        self._clip_chain_depth += 1
        try:
            clip.outer = self.get_clippath(self.definitions[ref])
        finally:
            self._clip_chain_depth -= 1
        return clip

    def print_unused_attributes(self, node: NodeTracker) -> None:
        """Print any attributes that were not used during rendering.

        This is a debugging helper to identify unsupported SVG attributes.

        Args:
            node: The NodeTracker object for the SVG node.
        """
        if logger.level > logging.DEBUG:
            return
        all_attrs = self.attrConverter.getAllAttributes(node.etree_element).keys()
        unused_attrs = [attr for attr in all_attrs if attr not in node.usedAttrs]
        if unused_attrs:
            logger.debug("Unused attrs: %s %s", node_name(node), unused_attrs)

    def _render_svg_in_image(
        self, image: NodeTracker, renderer: Any, svg: NodeTracker, group: Any
    ) -> None:
        """Render the <svg> document referenced by an <image> into its viewport.

        The width and height of the <image> replace those of the referenced
        document, and its preserveAspectRatio replaces the document's one
        (SVG 1.1 §5.7). They are restored afterwards, as the same document can
        be referenced again with another size.
        """
        attrib = svg.etree_element.attrib
        viewport = {
            "width": image.getAttribute("width"),
            "height": image.getAttribute("height"),
            "preserveAspectRatio": image.getAttribute("preserveAspectRatio")
            or "xMidYMid meet",
        }
        saved = {name: attrib.get(name) for name in viewport}
        for name, value in viewport.items():
            if value:
                attrib[name] = value
        try:
            renderer.renderNode(svg, parent=group)
        finally:
            for name, value in saved.items():
                if value is None:
                    attrib.pop(name, None)
                else:
                    attrib[name] = value

    def apply_node_attr_to_group(self, node: NodeTracker, group: Any) -> None:
        """Apply common attributes (transform, x, y) from a node to a group.

        Args:
            node: The NodeTracker object for the SVG node.
            group: The ReportLab Group to apply the attributes to.
        """
        transform = self.attrConverter.getTransform(node)
        x, y = self.shape_converter.convert_length_attrs(node, "x", "y")
        if x or y:
            transform += f" translate({x}, {y})"
        if transform:
            self.shape_converter.applyTransformOnGroup(transform, group)

    def xlink_href_target(
        self, node: NodeTracker, group: Optional[Group] = None
    ) -> Any:
        """Resolve an xlink:href attribute to its target.

        The target can be an internal fragment, an external SVG file, or a
        raster image.

        Args:
            node: The NodeTracker object for the SVG node with the href attribute.
            group: The parent group, used for delayed rendering.

        Returns:
            - A tuple (renderer, node) for vector targets.
            - A PIL Image object for raster images.
            - None if the target cannot be resolved.
        """
        xlink_href = _href_of(node)
        if not xlink_href:
            return None

        # First handle any raster embedded image data
        match = re.match(r"^data:image/(jpe?g|png);base64", xlink_href)
        if match:
            try:
                image_data = base64.decodebytes(
                    xlink_href[(match.span(0)[1] + 1) :].encode("ascii")
                )
                bytes_stream = BytesIO(image_data)

                image = PILImage.open(bytes_stream, formats=DATA_URI_IMAGE_FORMATS)
                if image.format == "PNG":
                    image.load()  # open() reads the header only
                return _convert_palette_to_rgba(image)
            except (
                ValueError,
                OSError,
                SyntaxError,
                PILImage.DecompressionBombError,
            ):
                # binascii.Error and UnicodeEncodeError are ValueErrors,
                # PIL.UnidentifiedImageError is an OSError and Pillow raises
                # SyntaxError for some broken PNG files
                logger.warning("Ignoring an image with invalid data in a data URI.")
                return None

        # From here, we can assume this is a path.
        iri: Optional[str]
        fragment: Optional[str]
        if "#" in xlink_href:
            iri, fragment = xlink_href.split("#", 1)
        else:
            iri, fragment = xlink_href, None

        if iri:
            # Only local relative paths are supported yet
            if not isinstance(self.source_path, str):
                logger.error(
                    "Unable to resolve image path %r as the SVG source is not "
                    "a file system path.",
                    iri,
                )
                return None
            # Absolute references were never supported ("Only local relative
            # paths are supported yet") and let a crafted SVG name any file the
            # process can read, so refuse them outright.
            if os.path.isabs(iri):
                logger.error("Refusing absolute external reference %r.", iri)
                return None
            path = os.path.normpath(
                os.path.join(os.path.dirname(self.source_path), iri)
            )
            # Optional containment for untrusted input: when a trusted root is
            # configured, refuse any reference resolving outside it. realpath
            # collapses symlinks so they cannot be used to escape. The default
            # (None) keeps the historical behaviour for relative references,
            # including "..".
            root = self.external_reference_root
            if root is not None:
                root = os.path.realpath(root)
                try:
                    contained = (
                        os.path.commonpath([root, os.path.realpath(path)]) == root
                    )
                except ValueError:
                    # Different drives or mixed path kinds: treat as out of root.
                    contained = False
                if not contained:
                    logger.error("Refusing out-of-root reference %r.", iri)
                    return None
            if not os.access(path, os.R_OK):
                return None
            if path == self.source_path:
                # Self-referencing, ignore the IRI part
                iri = None

        if iri:
            if path.endswith(".svg"):
                if path in self._parent_chain:
                    logger.error("Circular reference detected in file.")
                    raise CircularRefError()
                if path not in self._external_svgs:
                    self._external_svgs[path] = ExternalSVG(path, self)
                ext_svg = self._external_svgs[path]
                if ext_svg.root_node is not None:
                    if fragment:
                        ext_frag = ext_svg.get_fragment(fragment)
                        if ext_frag is not None:
                            return ext_svg.renderer, ext_frag
                    else:
                        return ext_svg.renderer, NodeTracker.from_xml_root(
                            ext_svg.root_node
                        )
            else:
                # A raster image path. The file is read and decoded to check it,
                # which takes long for a large image, so it is checked once: an
                # image that many <use> elements bring in is not decoded for each.
                if path not in self._checked_images:
                    try:
                        # Refuse the formats that are not raster images, such as
                        # EPS, before ReportLab opens the file with any decoder
                        with PILImage.open(path, formats=_file_image_formats()):
                            pass
                        # This will catch invalid images
                        PDFImage(path, 0, 0)
                        self._checked_images[path] = True
                    except (OSError, PILImage.DecompressionBombError):
                        self._checked_images[path] = False
                        logger.error("Unable to read the image %s. Skipping...", path)
                        return None
                elif not self._checked_images[path]:
                    return None
                return path

        elif fragment:
            # A pointer to an internal definition
            if fragment in self.definitions:
                return self, self.definitions[fragment]
            else:
                # The missing definition should appear later in the file
                self.waiting_use_nodes[fragment].append((node, group))
                return DELAYED

        # The target could not be resolved (e.g. an external SVG with no root
        # node, or an unresolved fragment): make the fall-through explicit.
        return None

    def renderTitle_(self, node: NodeTracker) -> None:
        """Handle the <title> element (currently a no-op)."""
        pass

    def renderDesc_(self, node: NodeTracker) -> None:
        """Handle the <desc> element (currently a no-op)."""
        pass

    def _parse_view_box(self, node: NodeTracker) -> Optional[Box]:
        """Return the viewBox of a node, or None if it has no valid one."""
        # viewBox defines a unitless user-coordinate space (SVG spec §8.1).
        # Parse as raw floats — never apply unit conversion here.
        try:
            values = [
                _parse_number(v)
                for v in node.getAttribute("viewBox").replace(",", " ").split()
            ]
        except ValueError:
            return None
        # Anything but four numbers, or a negative size, is invalid and ignored
        if len(values) != 4 or values[2] < 0 or values[3] < 0:
            return None
        return Box(*values)

    def _has_empty_view_box(self, node: NodeTracker) -> bool:
        """Tell whether the viewBox of a node has no width or height.

        Such a viewBox disables the rendering of the content.
        """
        view_box = self._parse_view_box(node)
        return view_box is not None and not (view_box.width and view_box.height)

    def get_box(self, svg_node: NodeTracker, default_box: bool = False) -> Box:
        """Get the viewBox or dimensions of an SVG node.

        Args:
            svg_node: The NodeTracker for the SVG node.
            default_box: If True, use width/height as a fallback.

        Returns:
            A Box tuple representing the dimensions.
        """
        view_box = self._parse_view_box(svg_node)
        if view_box:
            return view_box
        # Without a valid viewBox, fall back to the width and height
        if default_box:
            # A nested <svg> without width or height is as large as its parent
            # viewport. The root has no parent viewport.
            parent = self.attrConverter.main_box
            width, height = self.shape_converter.convert_length_attrs(
                svg_node,
                "width",
                "height",
                defaults=(parent.width, parent.height) if parent else (0.0, 0.0),
            )
            return Box(0, 0, width, height)
        return Box(0, 0, 0, 0)  # fallback

    def _add_style_rules(self, node: NodeTracker) -> None:
        """Add the rules of all the <style> elements in the tree of `node`."""
        svg_ns = node.nsmap.get(None)
        style_tag = f"{{{svg_ns}}}style" if svg_ns else "style"
        for style_node in node.iter_subtree():
            if style_node.tag == style_tag:
                self.renderStyle(style_node)

    def renderSvg(self, node: NodeTracker, outermost: bool = False) -> Any:
        """Render an <svg> element into a ReportLab Group.

        Args:
            node: The NodeTracker for the <svg> element.
            outermost: True if this is the root <svg> element.

        Returns:
            A ReportLab Group containing the rendered content.
        """
        _saved_preserve_space = self.shape_converter.preserve_space
        self.shape_converter.preserve_space = (
            node.getAttribute(f"{{{XML_NS}}}space") == "preserve"
        )
        view_box = self.get_box(node, default_box=True)
        _saved_box = self.attrConverter.main_box
        if view_box:
            self.attrConverter.set_box(view_box)

        # Rendering all definition nodes first. The gradients in them can be styled
        # by a <style> that comes after them, so all of its rules are added before.
        self._add_style_rules(node)
        svg_ns = node.nsmap.get(None)
        for def_node in node.iter_subtree():
            if def_node.tag == (f"{{{svg_ns}}}defs" if svg_ns else "defs"):
                self.renderG(def_node)

        group = Group()
        for child in node.iter_children():
            self.renderNode(child, group)
        if self._has_empty_view_box(node):
            # The children are still read, as others may refer to them
            group.contents = []
        self.shape_converter.preserve_space = _saved_preserve_space
        self.attrConverter.set_box(_saved_box)

        # Translating
        if not outermost:
            x, y = self.shape_converter.convert_length_attrs(node, "x", "y")
            if x or y:
                group.translate(x or 0, y or 0)

        # Scaling
        if not view_box and outermost:
            # Apply only the 'reverse' y-scaling (PDF 0,0 is bottom left)
            group.scale(1, -1)
        elif view_box:
            width, height = self.shape_converter.convert_length_attrs(
                node, "width", "height", defaults=(None,) * 2
            )
            # Per SVG 1.1 §5.1.2, a nested <svg> with omitted width/height
            # defaults them to "100%" of the parent viewport. (SVG 2 §8.2
            # technically changed this so that omitting either resolves to 0
            # and disables rendering, but no browser implements that and most
            # real-world SVGs still rely on the 1.1 behavior.) Without this
            # fallback, an inner <svg viewBox="0 0 N N"> with no explicit
            # width/height renders content at viewBox-unit size instead of
            # filling the parent slot.
            if not outermost and _saved_box is not None:
                if width is None:
                    width = _saved_box.width
                if height is None:
                    height = _saved_box.height
            # Fall back to viewBox dimensions (user units) when no explicit size.
            # render() does the same, so Drawing size = viewBox × PX_TO_PT.
            if width is None:
                width = view_box.width
            if height is None:
                height = view_box.height
            # view_box is in user units. The outermost viewport is in pt, so its
            # scale converts user units to pt; a nested viewport is in the user
            # units of its parent, which are already scaled to pt.
            unit = PX_TO_PT if outermost else 1
            x_scale = (width * unit) / view_box.width if view_box.width else 1
            y_scale = (height * unit) / view_box.height if view_box.height else 1

            # Apply preserveAspectRatio (default: xMidYMid meet)
            par = (node.getAttribute("preserveAspectRatio") or "xMidYMid meet").strip()
            par_tokens = par.split()
            align = par_tokens[0] if par_tokens else "xMidYMid"
            meet_or_slice = par_tokens[1] if len(par_tokens) > 1 else "meet"

            if align != "none":
                if meet_or_slice == "slice":
                    uniform_scale = max(x_scale, y_scale)
                else:  # meet (default)
                    uniform_scale = min(x_scale, y_scale)

                # Compute translation to align content within canvas (in pts)
                width_pt = width * unit
                height_pt = height * unit
                scaled_vb_w = view_box.width * uniform_scale
                scaled_vb_h = view_box.height * uniform_scale
                # Horizontal alignment
                if align.startswith("xMin"):
                    tx = 0
                elif align.startswith("xMax"):
                    tx = width_pt - scaled_vb_w
                else:  # xMid (default)
                    tx = (width_pt - scaled_vb_w) / 2
                # Vertical alignment. The outermost viewport is in PDF space, where y
                # increases upward; a nested one is in the space of its parent, where
                # y increases downward.
                if "YMin" in align:
                    ty = 0 if not outermost else height_pt - scaled_vb_h
                elif "YMax" in align:
                    ty = height_pt - scaled_vb_h if not outermost else 0
                else:  # YMid (default)
                    ty = (height_pt - scaled_vb_h) / 2
                if tx or ty:
                    group.translate(tx, ty)

                x_scale = y_scale = uniform_scale
            group.scale(x_scale, y_scale * (-1 if outermost else 1))
            if not outermost and (view_box.x or view_box.y):
                # The corner of the viewBox is the corner of the viewport (the
                # outermost <svg> is moved by render())
                group.translate(-view_box.x, -view_box.y)

            if (
                not outermost
                and group.contents
                and self._clips_overflow(node)
                and self._overflows_viewport(group, (x or 0, y or 0, width, height))
            ):
                # What is outside of the viewport is not drawn, as in browsers; a
                # drawing that fits in it is left as it is
                viewport = ClippingPath()
                viewport.moveTo(x or 0, y or 0)
                viewport.lineTo((x or 0) + width, y or 0)
                viewport.lineTo((x or 0) + width, (y or 0) + height)
                viewport.lineTo(x or 0, (y or 0) + height)
                viewport.closePath()
                clipped = Group()
                clipped.add(viewport)
                clipped.add(group)
                return clipped

        return group

    @classmethod
    def _overflows_viewport(
        cls, group: Group, viewport: tuple[float, float, float, float]
    ) -> bool:
        """Tell whether a group goes out of a viewport; with no bounds, it does not."""
        bounds = _bounds_of(group)
        return bounds is not None and cls._overflows(
            cast(tuple[float, float, float, float], bounds), viewport
        )

    @staticmethod
    def _overflows(
        bounds: tuple[float, float, float, float],
        viewport: tuple[float, float, float, float],
    ) -> bool:
        """Tell whether bounds (x0, y0, x1, y1) go out of a viewport (x, y, w, h)."""
        x0, y0, x1, y1 = bounds
        x, y, width, height = viewport
        tolerance = 1e-6
        return (
            x0 < x - tolerance
            or y0 < y - tolerance
            or x1 > x + width + tolerance
            or y1 > y + height + tolerance
        )

    def _clips_overflow(self, node: NodeTracker) -> bool:
        """Tell whether the content of a nested <svg> is clipped to its viewport.

        It is, unless the overflow property is visible or auto. It is not inherited.
        """
        self.attrConverter._applyStyleRules(node)
        overflow = node.getAttribute("overflow").replace("!important", "").strip()
        return overflow.lower() not in ("visible", "auto")

    def renderG(self, node: NodeTracker, clipping: Optional[Any] = None) -> Any:
        """Render a <g> element into a ReportLab Group.

        Args:
            node: The NodeTracker for the <g> element.
            clipping: An optional clipping path to apply.

        Returns:
            A ReportLab Group containing the rendered content.
        """
        transform = self.attrConverter.getTransform(node)
        gr = Group()
        for child in node.iter_children():
            self.renderNode(child, parent=gr)
        if clipping:
            if gr.contents:
                gr.contents[0:0] = _clip_items(clipping, lambda: _bounds_of(gr))
            else:
                gr.contents.insert(0, clipping)

        if transform:
            self.shape_converter.applyTransformOnGroup(transform, gr)

        return gr

    def renderSwitch(
        self, node: NodeTracker, clipping: Optional[Any] = None
    ) -> Optional[Any]:
        """Render a <switch> element by evaluating each child's conditions.

        Per the SVG spec, the first child whose requiredFeatures,
        requiredExtensions, and systemLanguage conditions are all satisfied
        is rendered; remaining children are skipped.
        """
        sys_lang = _default_language()
        sys_lang_prefix = sys_lang.split("_")[0]

        for child in node:
            # requiredExtensions: svglib supports no external extensions, and an
            # empty value is false too
            if child.attrib.get("requiredExtensions") is not None:
                continue
            # requiredFeatures: all listed features must be supported
            required = child.attrib.get("requiredFeatures", "")
            if required:
                features = required.split()
                if not all(f.lower() in SUPPORTED_SVG_FEATURES for f in features):
                    continue
            # systemLanguage: at least one tag must match the system locale
            # An empty value is false: it matches no language
            sys_language = child.attrib.get("systemLanguage")
            if sys_language is not None:
                tags = [t.strip() for t in sys_language.split(",")]
                if not any(t and t in (sys_lang, sys_lang_prefix) for t in tags):
                    continue
            # This child's conditions are satisfied — render it
            gr = Group()
            self.renderNode(child, parent=gr)
            if clipping is not None:
                for clip in _clip_items(clipping):
                    gr.add(clip)
            return gr

        return None

    def renderStyle(self, node: NodeTracker) -> None:
        """Render a <style> element by adding its content to the CSS matcher."""
        # An element is added once, however many times it is rendered
        if node.etree_element.get("__style_added"):
            return
        node.etree_element.set("__style_added", "1")
        if self.attrConverter.css_rules is not None:
            self.attrConverter.css_rules.add_styles(node.text or "")
            self.attrConverter._resolved_vars.clear()

    def renderSymbol(self, node: NodeTracker) -> Any:
        """Render a <symbol> element as a ReportLab Group."""
        return self.renderG(node)

    def renderA(self, node: NodeTracker) -> Any:
        """Render an <a> element as a ReportLab Group (no linking support)."""
        return self.renderG(node)

    def _use_origin(self, element: Any) -> str:
        """Return the key of the element a target was cloned from (or its own)."""
        origin = element.get("__use_origin")
        if origin is None:
            origin = str(next(self._use_expansions.origin_ids))
            element.set("__use_origin", origin)
        return cast(str, origin)

    def renderUse(
        self,
        node: NodeTracker,
        group: Optional[Group] = None,
        clipping: Optional[Any] = None,
    ) -> Any:
        """Render a <use> element by cloning a defined element.

        Args:
            node: The NodeTracker for the <use> element.
            group: The parent group to render into.
            clipping: An optional clipping path to apply.

        Returns:
            A ReportLab Group containing the rendered content.
        """
        if group is None:
            group = Group()

        if self._use_expansions.exhausted:
            return group
        self._use_expansions.count += 1
        if self._use_expansions.count > MAX_USE_EXPANSIONS:
            if self._use_expansions.count == MAX_USE_EXPANSIONS + 1:
                logger.error(
                    "Too many <use> expansions (limit is %d), skipping the rest",
                    MAX_USE_EXPANSIONS,
                )
            return group

        try:
            item = self.xlink_href_target(node, group=group)
        except CircularRefError:
            node.parent.etree_element.remove(node.etree_element)
            return group
        if item is None:
            return
        elif isinstance(item, str):
            logger.error("<use> nodes cannot reference bitmap image files")
            return
        elif item is DELAYED:
            return group
        else:
            item = item[1]  # [0] is the renderer, not used here.

        # Rendering a clone can rebind an id to the cloned element, so key on
        # the element the target was originally cloned from.
        target = self._use_origin(item.etree_element)
        if item.etree_element is node.etree_element or target in self._use_stack:
            logger.error("Circular <use> reference detected, skipping.")
            return group

        needs_clone = len(node.getchildren()) == 0
        if needs_clone and not self._use_expansions.allow_clone(item.etree_element):
            return group

        self._use_stack.append(target)
        try:
            if clipping:
                for clip in _clip_items(clipping):
                    group.add(clip)
            if needs_clone:
                # Append a copy of the referenced node as the <use> child (if not
                # already done)
                node.append(copy.deepcopy(item))
            symbol = list(node.iter_children())[-1]
            if node_name(symbol) == "svg":
                self._render_used_svg(node, symbol, group)
            else:
                self.renderNode(symbol, parent=group)
            if (
                node_name(symbol) == "symbol"
                and group.contents
                and isinstance(group.contents[-1], Group)
            ):
                self._fit_symbol_to_viewport(node, symbol, group)
            self.apply_node_attr_to_group(node, group)
        finally:
            self._use_stack.pop()
        return group

    def _render_used_svg(self, use: NodeTracker, svg: NodeTracker, group: Any) -> None:
        """Render the <svg> that a <use> refers to, with the size of the <use>.

        The width and height of the <use> replace those of the <svg> (SVG 2
        section 5.6). Without them the <svg> keeps its own, and auto is ignored.
        They are restored afterwards, as the copy can be referenced again.
        """
        self.attrConverter._applyStyleRules(use)
        self.attrConverter._applyStyleRules(svg)
        attrib = svg.etree_element.attrib
        saved = {name: attrib.get(name) for name in ("width", "height")}
        for name in saved:
            value = _without_important(use.getAttribute(name) or "")
            if value and value != "auto":
                attrib[name] = value
        try:
            self.renderNode(svg, parent=group)
        finally:
            for name, original in saved.items():
                if original is None:
                    attrib.pop(name, None)
                else:
                    attrib[name] = original

    def _fit_symbol_to_viewport(
        self, use: NodeTracker, symbol: NodeTracker, group: Group
    ) -> None:
        """Map the viewBox of a <symbol> to the viewport that its <use> makes.

        The viewport is the width and height of the <use>, which are the ones of the
        <symbol>, else 100% of the parent viewport, with its corner at the x and y of
        the <use>. The viewBox is scaled to it as preserveAspectRatio says, as for an
        <svg>.
        """
        if self._has_empty_view_box(symbol):
            group.contents = []
            return
        view_box = self.get_box(symbol)
        if not (view_box.width and view_box.height):
            return
        width, height = self.shape_converter.convert_length_attrs(
            use, "width", "height", defaults=(None,) * 2
        )
        symbol_width, symbol_height = self.shape_converter.convert_length_attrs(
            symbol, "width", "height", defaults=(None,) * 2
        )
        if width is None:
            width = symbol_width
        if height is None:
            height = symbol_height
        main_box = self.attrConverter.main_box
        if width is None:
            width = main_box.width if main_box else view_box.width
        if height is None:
            height = main_box.height if main_box else view_box.height
        x_scale = width / view_box.width
        y_scale = height / view_box.height
        tx = ty = 0.0
        par = (symbol.getAttribute("preserveAspectRatio") or "xMidYMid meet").split()
        align = par[0] if par else "xMidYMid"
        if align != "none":
            slice_ = len(par) > 1 and par[1] == "slice"
            x_scale = y_scale = (max if slice_ else min)(x_scale, y_scale)
            free_x = width - view_box.width * x_scale
            free_y = height - view_box.height * y_scale
            tx = (
                0
                if align.startswith("xMin")
                else free_x
                if "xMax" in align
                else free_x / 2
            )
            ty = 0 if "YMin" in align else free_y if "YMax" in align else free_y / 2
        fitted = Group()
        fitted.add(group.contents.pop())
        fitted.translate(tx, ty)
        fitted.scale(x_scale, y_scale)
        fitted.translate(-view_box.x, -view_box.y)
        overflows = False
        if self._clips_overflow(symbol):
            try:
                bounds = fitted.getBounds()
            except ValueError:
                # A clip path without points has no bounds
                bounds = None
            # An empty group has no bounds either: there is nothing to clip
            overflows = bounds is not None and self._overflows(
                bounds, (0, 0, width, height)
            )
        if overflows:
            # What is outside of the viewport of the <use> is not drawn, as in
            # browsers; a drawing that fits in it is left as it is
            viewport = ClippingPath()
            viewport.moveTo(0, 0)
            viewport.lineTo(width, 0)
            viewport.lineTo(width, height)
            viewport.lineTo(0, height)
            viewport.closePath()
            clipped = Group()
            clipped.add(viewport)
            clipped.add(fitted)
            fitted = clipped
        group.add(fitted)
        return None


class SvgShapeConverter:
    """An abstract class for converting SVG shapes to another format.

    Subclasses should implement `convertX` methods for each SVG shape `X`
    (e.g., `convertRect`, `convertCircle`).
    """

    def __init__(
        self,
        path: SVGSource,
        attrConverter: Optional[Svg2RlgAttributeConverter] = None,
    ) -> None:
        """Initialize the shape converter with its source and attribute converter."""
        self.attrConverter = attrConverter or Svg2RlgAttributeConverter()
        self.svg_source_file = path
        self.preserve_space = False
        self.definitions: dict[str, Any] = {}
        self._text_path_samplers: dict[str, Optional[PathSampler]] = {}

    @classmethod
    def get_handled_shapes(cls) -> list[str]:
        """Return a list of SVG shape names that this converter can handle."""
        return [key[7:].lower() for key in dir(cls) if key.startswith("convert")]


def _clear_fill(item: Any) -> None:
    """Remove the fill of a shape, or of all the shapes in a group."""
    if isinstance(item, Group):
        for child in item.contents:
            _clear_fill(child)
    elif getattr(item, "fillColor", None) is not None:
        item.fillColor = None


def _set_stroke(item: Any, color: Any) -> None:
    """Stroke a shape, or all the shapes in a group, with a color and its opacity."""
    if isinstance(item, Group):
        for child in item.contents:
            _set_stroke(child, color)
    elif not isinstance(item, String):  # ReportLab cannot stroke a string
        opacity = getattr(item, "strokeOpacity", None)
        item.strokeColor = color
        item.strokeOpacity = color.alpha * (1.0 if opacity is None else opacity)


_PAINT_ORDER_KEYWORDS = ("fill", "stroke", "markers")


def _stroke_is_under_fill(paint_order: str) -> bool:
    """Tell if a 'paint-order' value paints the stroke of a shape before its fill.

    The keywords it lists come first, in that order, and the ones it leaves out
    follow in the order fill, stroke, markers. An invalid value is ignored.
    """
    listed = _without_important(paint_order).lower().split()
    if not listed or len(set(listed)) != len(listed):
        return False
    if any(keyword not in _PAINT_ORDER_KEYWORDS for keyword in listed):
        return False
    order = listed + [k for k in _PAINT_ORDER_KEYWORDS if k not in listed]
    return order.index("stroke") < order.index("fill")


def _paints_of(item: Any) -> tuple[bool, bool]:
    """Tell if a shape, or the shapes in a group, have a fill and have a stroke."""
    if isinstance(item, ClippingPath):
        return False, False
    if isinstance(item, Group):
        paints = [_paints_of(child) for child in item.contents]
        return any(fill for fill, _ in paints), any(stroke for _, stroke in paints)
    return (
        getattr(item, "fillColor", None) is not None,
        getattr(item, "strokeColor", None) is not None,
    )


def _stroke_under_fill(item: Any) -> Any:
    """Return a shape, or a group, with the stroke of its shapes under their fill.

    A shape that has both a fill and a stroke becomes two shapes, the stroke and then
    the fill, as ReportLab always paints the fill first. The shapes that are already
    apart, such as the filled copy of a polyline, change places.
    """
    if isinstance(item, Group):
        item.contents = [_stroke_under_fill(child) for child in item.contents]
        paints = [_paints_of(child) for child in item.contents]
        fills = [i for i, (fill, stroke) in enumerate(paints) if fill and not stroke]
        strokes = [i for i, (fill, stroke) in enumerate(paints) if stroke and not fill]
        contents = list(item.contents)
        for index, source in zip(sorted(fills + strokes), strokes + fills):
            item.contents[index] = contents[source]
        return item
    if _paints_of(item) != (True, True) or not hasattr(item, "copy"):
        return item
    stroke = item.copy()
    stroke.fillColor = None
    fill = item.copy()
    fill.strokeColor = None
    return Group(stroke, fill)


def _href_of(node: Any) -> str:
    """Return the link of a node, from 'href' or else from 'xlink:href'.

    SVG 2 replaced 'xlink:href' with 'href', which wins when a node has both.
    """
    href = node.attrib.get("href")
    if href is None:
        href = node.attrib.get("{http://www.w3.org/1999/xlink}href", "")
    return href


def _starts_with_moveto(path_data: str) -> bool:
    """Tell whether path data starts with a moveto, without which it is not drawn."""
    return path_data.lstrip().startswith(("M", "m"))


def _valid_paint(ac: Any, node: Any, name: str, value: Any, default: Any) -> Any:
    """Skip a fill or stroke that is not a paint, as if it was not set.

    A browser ignores such a value, so the shape takes the value it would
    inherit, or the default.
    """
    skipped = False
    while isinstance(value, str):
        text = _without_important(value).strip()
        if text.lower() == "none" or text.startswith("url("):
            return value
        if text and ac.convertColor(text) is not None:
            return value
        if not text:
            return default if skipped else value
        skipped = True
        node = node.parent
        if node is None:
            return default
        value = ac.findAttr(node, name)
    return value


def _without_important(value: Any) -> Any:
    """A style value without its !important flag."""
    if isinstance(value, str):
        return value.replace("!important", "").strip()
    return value


class _TextChunk:
    """A run of text that text-anchor aligns as one piece (SVG 1.1 §10.9.1)."""

    def __init__(self, start: float, anchor: str) -> None:
        self.start = start
        self.end = start
        self.anchor = anchor
        self.shapes: list[String] = []
        self.fragments = 0
        self.whole = True

    def add(self, shape: String, end: float) -> None:
        self.shapes.append(shape)
        self.fragments += 1
        self.end = end

    def align(self) -> None:
        """Move the strings by the width of the chunk, as its anchor asks.

        A single string is left to its own textAnchor.
        """
        factor = {"middle": 0.5, "end": 1.0}.get(self.anchor)
        if factor is None or self.fragments < 2 or not self.whole:
            return
        shift = (self.end - self.start) * factor
        for shape in self.shapes:
            shape.x -= shift
            shape.textAnchor = "start"


class Svg2RlgShapeConverter(SvgShapeConverter):
    """A class for converting SVG shapes to ReportLab Graphics shapes."""

    def convertShape(self, name: str, node: Any, clipping: Optional[Any] = None) -> Any:
        """Convert an SVG shape by calling the appropriate `convertX` method.

        Args:
            name: The name of the SVG shape (e.g., "rect", "circle").
            node: The lxml node for the shape.
            clipping: An optional clipping path to apply.

        Returns:
            A ReportLab shape object, or a Group if transforms or clipping
            are applied.
        """
        method_name = f"convert{name.capitalize()}"
        shape = getattr(self, method_name)(node)
        if not shape:
            return
        if name not in ("path", "polyline", "text"):
            # Only apply style where the convert method did not apply it.
            self.applyStyleOnShape(shape, node)
        transform = self.attrConverter.getTransform(node)

        if clipping:
            group = Group()
            bounds = shape.getBounds()
            if name == "image":
                # The bounding box of an image is its viewport, whatever the
                # preserveAspectRatio does to the picture in it
                x, y, width, height = self.convert_length_attrs(
                    node, "x", "y", "width", "height"
                )
                if width and height:
                    bounds = (x, y, x + width, y + height)
            for clip in _clip_items(clipping, lambda: bounds):
                group.add(clip)
            group.add(shape)
            shape = group

        if transform:
            if not isinstance(shape, Group):
                group = Group()
                group.add(shape)
                shape = group

            # Matrix multiplication is non-commutative, need to apply in order
            temp_group = Group()
            self.applyTransformOnGroup(transform, temp_group)
            shape.transform = mmult(temp_group.transform, shape.transform)

        return shape

    def convert_length_attrs(
        self,
        node: Any,
        *attrs: str,
        em_base: Optional[float] = None,
        lists: bool = False,
        **kwargs: Any,
    ) -> list[float]:
        """Convert a list of length attributes from a node.

        Args:
            node: The lxml node.
            *attrs: The names of the attributes to convert.
            em_base: The base font size for 'em' units; by default the font
                size of the node, as in CSS.
            lists: Whether an attribute may hold a list of lengths, as the x and y
                of a text do. Otherwise a list is invalid and the default is used.
            **kwargs: Can include 'defaults' for fallback values.

        Returns:
            A list of converted lengths in points.
        """
        getAttr = (
            node.getAttribute
            if hasattr(node, "getAttribute")
            else lambda attr: node.attrib.get(attr, "")
        )
        convLength = self.attrConverter.convertLength
        defaults = kwargs.get("defaults", (0.0,) * len(attrs))
        if em_base is None:
            relative = any(
                getAttr(attr).strip().endswith(("em", "ex")) for attr in attrs
            )
            if not relative:
                em_base = DEFAULT_FONT_SIZE / PX_TO_PT
            elif hasattr(node, "parent"):
                em_base = self.attrConverter.findFontSize(node)
            else:  # the root <svg>, an lxml element
                em_base = self.attrConverter.root_font_size
        lengths = []
        for attr, default in zip(attrs, defaults):
            value = getAttr(attr)
            try:
                length = convLength(
                    value, attr_name=attr, em_base=em_base, default=default
                )
            except ValueError:
                # An invalid value is ignored, as in browsers
                logger.warning("Ignoring invalid length %s=%r", attr, value)
                length = default
            if isinstance(length, list) and not lists:
                # Several numbers in an attribute of one length are invalid
                logger.warning("Ignoring invalid length %s=%r", attr, value)
                length = default
            lengths.append(length)
        return lengths  # type: ignore

    def convertLine(self, node: Any) -> Line:
        """Convert an SVG <line> element to a ReportLab Line."""
        points = self.convert_length_attrs(node, "x1", "y1", "x2", "y2")
        nudge_points(points)
        return Line(*points)

    def convertRect(self, node: Any) -> Optional[Union[Rect, Path]]:
        """Convert an SVG <rect> element to a ReportLab Rect."""
        x, y, width, height, rx, ry = self.convert_length_attrs(
            node, "x", "y", "width", "height", "rx", "ry"
        )
        if width < 0 or height < 0:
            # A negative size is an error, and the element is not drawn
            logger.warning("Ignoring a <rect> with a negative width or height")
            return None
        # A negative radius is invalid, so it is as if it was missing
        rx, ry = max(rx, 0), max(ry, 0)
        # A missing radius is the other one, and then both are limited to half the size
        if rx and not ry:
            ry = rx
        elif ry and not rx:
            rx = ry
        rx = min(rx, width / 2)
        ry = min(ry, height / 2)

        rect = Rect(x, y, width, height, rx=rx, ry=ry)
        if rx and ry and rx != ry:
            # The PDF renderer of ReportLab draws a rounded Rect with rx for both
            # radii, so corners with two different radii are drawn as a path
            return self.shapeToPath(rect)
        return rect

    def convertCircle(self, node: Any) -> Optional[Circle]:
        """Convert an SVG <circle> element to a ReportLab Circle."""
        cx, cy, r = self.convert_length_attrs(node, "cx", "cy", "r")
        if r < 0:
            logger.warning("Ignoring a <circle> with a negative radius")
            return None
        return Circle(cx, cy, r)

    def convertEllipse(self, node: Any) -> Optional[Ellipse]:
        """Convert an SVG <ellipse> element to a ReportLab Ellipse."""
        # A radius that is missing is the other one (SVG 2)
        # "auto" is the same as a missing radius
        given = [
            name
            for name in ("rx", "ry")
            if node.getAttribute(name).strip().lower() not in ("", "auto")
        ]
        rx_name = "rx" if "rx" in given else "ry"
        ry_name = "ry" if "ry" in given else "rx"
        cx, cy = self.convert_length_attrs(node, "cx", "cy")
        rx, ry = self.convert_length_attrs(node, rx_name, ry_name) if given else (0, 0)
        if rx < 0 or ry < 0:
            # A negative radius is invalid, so it is as if it was missing
            rx, ry = (ry if rx < 0 else rx), (rx if ry < 0 else ry)
            if rx < 0:
                logger.warning("Ignoring an <ellipse> with negative radii")
                return None
        return Ellipse(cx, cy, rx, ry)

    def _read_points(self, node: Any) -> list[float]:
        """Read the ``points`` attribute, up to the first value that is invalid."""
        values = separate_numbers(node.getAttribute("points").replace(",", " "))
        points = []
        for value in values.split():
            try:
                points.append(cast(float, self.attrConverter.convertLength(value)))
            except ValueError:
                # The points are drawn up to the error, as in browsers
                logger.warning(
                    "Ignoring the points of %r after an invalid value", value
                )
                break
        return points

    def convertPolyline(self, node: Any) -> Optional[Any]:
        """Convert an SVG <polyline> element to a ReportLab PolyLine."""
        points = self._read_points(node)
        if len(points) % 2:
            # The points are drawn up to the error, so without the unpaired one
            logger.warning("Ignoring the last coordinate of an odd number of points")
            points.pop()
        if not points:
            # No coordinates, invalid polyline
            return None

        nudge_points(points)
        polyline = PolyLine(points)
        self.applyStyleOnShape(polyline, node)
        has_fill = self.attrConverter.findAttr(node, "fill") not in ("", "none")

        if has_fill:
            # ReportLab doesn't fill polylines, so we are creating a polygon
            # polygon copy of the polyline, but without stroke.
            group = Group()
            polygon = Polygon(points)
            self.applyStyleOnShape(polygon, node)
            polygon.strokeColor = None
            group.add(polygon)
            group.add(polyline)
            return group

        return polyline

    def convertPolygon(self, node: Any) -> Optional[Polygon]:
        """Convert an SVG <polygon> element to a ReportLab Polygon."""
        points = self._read_points(node)
        if len(points) % 2:
            # The points are drawn up to the error, so without the unpaired one
            logger.warning("Ignoring the last coordinate of an odd number of points")
            points.pop()
        if not points:
            # No coordinates, invalid polygon
            return None
        nudge_points(points)
        shape = Polygon(points)

        return shape

    def convertText(self, node: Any) -> Any:
        """Convert an SVG <text> element to a ReportLab Group of Strings."""
        attrConv = self.attrConverter
        xml_space = node.getAttribute(f"{{{XML_NS}}}space")
        if xml_space:
            preserve_space = xml_space == "preserve"
        else:
            preserve_space = self.preserve_space

        gr = Group()

        frag_lengths: list[float] = []
        # The text chunks, which text-anchor aligns as a whole
        chunks: list[_TextChunk] = []
        chunk: Optional[_TextChunk] = None

        dx0: float = 0
        dy0: float = 0
        x1: Union[float, list[float]] = 0
        y1: Union[float, list[float]] = 0
        ff = attrConv.findAttr(node, "font-family") or DEFAULT_FONT_NAME
        fw = attrConv.findAttr(node, "font-weight") or DEFAULT_FONT_WEIGHT
        fstyle = attrConv.findAttr(node, "font-style") or DEFAULT_FONT_STYLE
        ff = attrConv.convertFontFamily(ff, fw, fstyle)
        fs = attrConv.findFontSize(node)  # user units, em_base
        x: list[float]
        y: list[float]
        x, y = self.convert_length_attrs(  # type: ignore
            node, "x", "y", em_base=fs, lists=True
        )
        # Spaces at the start of the text are dropped, like a space after a space
        after_space = True
        for subnode, text, is_tail in iter_text_node(node, preserve_space):
            # Text with display="none" is not drawn and takes no space
            if self._is_text_not_displayed(subnode, node):
                continue
            if not is_tail and node_name(subnode) == "textPath":
                gr.add(self.convertTextPath(subnode, node, preserve_space))
            if _is_inside_text_path(subnode, node):
                after_space = False
                continue
            if not text:
                continue
            if not preserve_space:
                # White space collapses across the elements of the text too
                if after_space and text.startswith(" "):
                    text = text[1:]
                    if not text:
                        continue
                after_space = text.endswith(" ")
            has_x, has_y = False, False
            dx: Union[float, list[float]] = 0
            dy: Union[float, list[float]] = 0
            baseLineShift: Union[float, int] = 0
            if not is_tail:
                x1, y1, dx, dy = self.convert_length_attrs(
                    subnode,
                    "x",
                    "y",
                    "dx",
                    "dy",
                    em_base=fs,
                    lists=True,
                )
                has_x, has_y = (
                    subnode.attrib.get("x", "") != "",
                    subnode.attrib.get("y", "") != "",
                )
                dx0 += dx[0] if isinstance(dx, list) else dx
                dy0 += dy[0] if isinstance(dy, list) else dy
            # baseline-shift is not inherited, so a value on an enclosing <g> must
            # not move the text. Look no further than the <text> element: text in a
            # nested <tspan> still sits on the shifted baseline of the one around it.
            baseLineShift_raw = ""
            shift_node = subnode
            while shift_node is not None and not baseLineShift_raw:
                attrConv._applyStyleRules(shift_node)
                baseLineShift_raw = (
                    shift_node.attrib.get("baseline-shift", "").strip().lower()
                )
                if baseLineShift_raw == "inherit":
                    baseLineShift_raw = ""
                if node_name(shift_node) == "text":
                    break
                shift_node = shift_node.parent
            baseLineShift_raw = baseLineShift_raw or "0"
            if baseLineShift_raw in ("sub", "super", "baseline"):
                baseLineShift = {"sub": -fs / 2, "super": fs / 2, "baseline": 0}[
                    baseLineShift_raw
                ]
            else:
                try:
                    if baseLineShift_raw.endswith("%"):
                        # A percentage of the line height, which svglib takes as the
                        # font size.
                        shift = float(baseLineShift_raw[:-1]) / 100 * fs
                    else:
                        converted = attrConv.convertLength(
                            baseLineShift_raw, em_base=fs
                        )
                        if not isinstance(converted, float):
                            raise ValueError(baseLineShift_raw)
                        shift = converted
                    if not math.isfinite(shift):
                        raise ValueError(baseLineShift_raw)
                    baseLineShift = shift
                except ValueError:
                    # An invalid value is ignored, as in browsers
                    logger.warning(
                        "Ignoring invalid baseline-shift=%r", baseLineShift_raw
                    )

            # Hidden text is not drawn, but it still takes its space
            visibility = attrConv.findAttr(subnode, "visibility")
            hidden = visibility in ("hidden", "collapse")

            # User units, like the x coordinates these widths are added to.
            frag_lengths.append(stringWidth(text, ff, fs))

            # When x, y, dx, or dy is a list, we calculate position for each char of
            # text.
            if any(isinstance(val, list) for val in (x1, y1, dx, dy)):
                # Characters placed one by one are anchored one by one
                if chunk is not None:
                    chunk.whole = False
                chunk = None
                if has_x:
                    xlist = x1 if isinstance(x1, list) else [x1]
                else:
                    xlist = [x + dx0 + sum(frag_lengths[:-1])]  # type: ignore
                if has_y:
                    ylist = y1 if isinstance(y1, list) else [y1]
                else:
                    ylist = [y + dy0]  # type: ignore
                dxlist = dx if isinstance(dx, list) else [dx]
                dylist = dy if isinstance(dy, list) else [dy]
                last_x, last_y, last_char = xlist[0], ylist[0], ""
                for char_x, char_y, char_dx, char_dy, char in itertools.zip_longest(
                    xlist, ylist, dxlist, dylist, text
                ):
                    if char is None:
                        break
                    if char_dx is None:
                        char_dx = 0
                    if char_dy is None:
                        char_dy = 0
                    new_x = char_dx + (
                        last_x + stringWidth(last_char, ff, fs)
                        if char_x is None
                        else char_x
                    )
                    new_y = char_dy + (last_y if char_y is None else char_y)
                    shape = String(new_x, -(new_y - baseLineShift), char)
                    self.applyStyleOnShape(shape, node)
                    if node_name(subnode) == "tspan":
                        self.applyStyleOnShape(shape, subnode)
                    if not hidden:
                        gr.add(shape)
                    last_x = new_x
                    last_y = new_y
                    last_char = char
            else:
                new_x = (x1 + dx) if has_x else (x + dx0 + sum(frag_lengths[:-1]))  # type: ignore
                new_y = (y1 + dy) if has_y else (y + dy0)  # type: ignore
                shape = String(new_x, -(new_y - baseLineShift), text)  # type: ignore
                self.applyStyleOnShape(shape, node)
                if node_name(subnode) == "tspan":
                    self.applyStyleOnShape(shape, subnode)
                if not hidden:
                    gr.add(shape)
                # An absolute position starts a new chunk; the text that follows
                # on from the one before it belongs to the same chunk
                start, step = cast(float, new_x), cast(float, dx)
                if (
                    chunk is None
                    or has_x
                    or has_y
                    or not math.isclose(start - chunk.end, step, abs_tol=1e-6)
                ):
                    chunk = _TextChunk(start, shape.textAnchor)
                    chunks.append(chunk)
                chunk.add(shape, start + frag_lengths[-1])

        for chunk in chunks:
            chunk.align()

        gr.scale(1, -1)

        return gr

    def _is_text_not_displayed(self, node: Any, text_node: Any) -> bool:
        """Tell whether a node in a <text>, or one around it, has display="none"."""
        while node is not None and node is not text_node:
            self.attrConverter._applyStyleRules(node)
            if _display_of(node, self.attrConverter) == "none":
                return True
            node = node.parent
        return False

    def _text_path_sampler(self, ref: str, target: Any) -> Optional[PathSampler]:
        """Return the sampler of the <path> a <textPath> follows, built once per id.

        Converting and flattening the path is the costly part of a <textPath>, so
        many references to one path would repeat it. The sampler is not changed
        when glyphs are placed, so it can be shared.
        """
        if ref not in self._text_path_samplers:
            self._text_path_samplers[ref] = self._build_text_path_sampler(target)
        return self._text_path_samplers[ref]

    def _build_text_path_sampler(self, target: Any) -> Optional[PathSampler]:
        outline = self.convertPath(target)
        if outline is None:
            return None
        path = outline.contents[-1]
        group = Group()
        if target.attrib.get("transform"):
            self.applyTransformOnGroup(target.attrib["transform"], group)
        a, b, c, d, e, f = group.transform
        coords = path.points
        moved = [
            v
            for x, y in zip(coords[::2], coords[1::2])
            for v in (a * x + c * y + e, b * x + d * y + f)
        ]
        return PathSampler(flatten_path(path.operators, moved))

    def convertTextPath(
        self, path_node: Any, text_node: Any, preserve_space: bool
    ) -> Group:
        """Convert an SVG <textPath> element to a Group of single glyph Strings.

        ReportLab can't draw text along a path, so every glyph becomes its own
        String, moved to the point of the path under its midpoint and rotated to
        the direction of the path there. Only <path> elements in the same document
        can be followed. `side`, `method`, `spacing`, `lengthAdjust` and the
        `dx`/`dy`/`rotate` attributes are not supported.
        """
        attrConv = self.attrConverter
        gr = Group()
        href = _href_of(path_node)
        # Only paths of the same document are followed.
        target = self.definitions.get(href[1:]) if href.startswith("#") else None
        if target is None or node_name(target) != "path":
            logger.warning("Ignoring <textPath> with unusable href %r.", href)
            return gr
        sampler = self._text_path_sampler(href[1:], target)
        if sampler is None:
            return gr

        glyphs: list[tuple[str, float, Any]] = []
        for subnode, text, _is_tail in iter_text_node(path_node, preserve_space):
            if not text:
                continue
            ff = attrConv.findAttr(subnode, "font-family") or DEFAULT_FONT_NAME
            fw = attrConv.findAttr(subnode, "font-weight") or DEFAULT_FONT_WEIGHT
            fstyle = attrConv.findAttr(subnode, "font-style") or DEFAULT_FONT_STYLE
            ff = attrConv.convertFontFamily(ff, fw, fstyle)
            fs = attrConv.findFontSize(subnode)
            for char in text:
                glyphs.append((char, stringWidth(char, ff, fs), subnode))

        advances = [advance for _, advance, _ in glyphs]
        offset_attr = path_node.attrib.get("startOffset", "").strip()
        start = 0.0
        try:
            if offset_attr.endswith("%"):
                start = _parse_number(offset_attr[:-1]) / 100 * sampler.length
            elif offset_attr:
                offset = attrConv.convertLength(offset_attr)
                if isinstance(offset, float):
                    start = offset
                else:
                    raise ValueError(offset_attr)
        except ValueError:
            # An invalid offset is ignored, as in browsers
            logger.warning("Ignoring invalid startOffset=%r", offset_attr)
        anchor = attrConv.findAttr(path_node, "text-anchor")
        if anchor == "middle":
            start -= sum(advances) / 2
        elif anchor == "end":
            start -= sum(advances)

        placements = place_glyphs_on_path(advances, sampler, start)
        for (char, advance, subnode), placement in zip(glyphs, placements):
            if placement is None or char.isspace():
                continue
            x, y, angle = placement
            shape = String(-advance / 2, 0, char)
            self.applyStyleOnShape(shape, text_node)
            for styled in (path_node, subnode):
                if styled is not text_node:
                    self.applyStyleOnShape(shape, styled)
            shape.textAnchor = "start"
            glyph = Group(shape)
            # The enclosing text group flips y, so mirror the SVG placement.
            glyph.translate(x, -y)
            glyph.rotate(-angle)
            gr.add(glyph)
        return gr

    def convertPath(self, node: Any) -> Optional[Any]:
        """Convert an SVG <path> element to a ReportLab Path."""
        d = node.get("d")
        if not d:
            return None
        if not _starts_with_moveto(d):
            # Path data starts with a moveto; without one nothing is drawn
            logger.warning("Ignoring a path that does not start with a moveto")
            return None
        normPath = normalise_svg_path(d)
        path = Path()
        points = path.points
        # Track subpaths needing to be closed later
        unclosed_subpath_pointers: list[int] = []
        subpath_start: list[float] = []
        lastop = ""
        last_quadratic_cp: Optional[tuple[float, float]] = None

        for i in range(0, len(normPath), 2):
            op: str
            nums: list[float]
            op, nums = normPath[i : i + 2]  # type: ignore

            if lastop in ("Z", "z") and op not in ("m", "M", "Z", "z"):
                # The next subpath starts where the closed one started
                path.moveTo(*subpath_start)

            if op in ("m", "M") and i > 0 and path.operators[-1] != _CLOSEPATH:
                unclosed_subpath_pointers.append(len(path.operators))

            # moveto absolute
            if op == "M":
                path.moveTo(*nums)
                subpath_start = points[-2:]
            # lineto absolute
            elif op == "L":
                path.lineTo(*nums)

            # moveto relative
            elif op == "m":
                if len(points) >= 2:
                    if lastop in ("Z", "z"):
                        starting_point = subpath_start
                    else:
                        starting_point = points[-2:]
                    xn, yn = starting_point[0] + nums[0], starting_point[1] + nums[1]
                    path.moveTo(xn, yn)
                else:
                    path.moveTo(*nums)
                subpath_start = points[-2:]
            # lineto relative
            elif op == "l":
                xn, yn = points[-2] + nums[0], points[-1] + nums[1]
                path.lineTo(xn, yn)

            # horizontal/vertical line absolute
            elif op == "H":
                path.lineTo(nums[0], points[-1])
            elif op == "V":
                path.lineTo(points[-2], nums[0])

            # horizontal/vertical line relative
            elif op == "h":
                path.lineTo(points[-2] + nums[0], points[-1])
            elif op == "v":
                path.lineTo(points[-2], points[-1] + nums[0])

            # cubic bezier, absolute
            elif op == "C":
                path.curveTo(*nums)
            elif op == "S":
                x2, y2, xn, yn = nums
                if len(points) < 4 or lastop not in {"c", "C", "s", "S"}:
                    xp, yp, x0, y0 = points[-2:] * 2
                else:
                    xp, yp, x0, y0 = points[-4:]
                xi, yi = x0 + (x0 - xp), y0 + (y0 - yp)
                path.curveTo(xi, yi, x2, y2, xn, yn)

            # cubic bezier, relative
            elif op == "c":
                xp, yp = points[-2:]
                x1, y1, x2, y2, xn, yn = nums
                path.curveTo(xp + x1, yp + y1, xp + x2, yp + y2, xp + xn, yp + yn)
            elif op == "s":
                x2, y2, xn, yn = nums
                if len(points) < 4 or lastop not in {"c", "C", "s", "S"}:
                    xp, yp, x0, y0 = points[-2:] * 2
                else:
                    xp, yp, x0, y0 = points[-4:]
                xi, yi = x0 + (x0 - xp), y0 + (y0 - yp)
                path.curveTo(xi, yi, x0 + x2, y0 + y2, x0 + xn, y0 + yn)

            # quadratic bezier, absolute
            elif op == "Q":
                x0, y0 = points[-2:]
                x1, y1, xn, yn = nums
                last_quadratic_cp = (x1, y1)
                (_, _), (x1, y1), (x2, y2), (_, _) = convert_quadratic_to_cubic_path(
                    (x0, y0), (x1, y1), (xn, yn)
                )
                path.curveTo(x1, y1, x2, y2, xn, yn)
            elif op == "T":
                if last_quadratic_cp is not None:
                    xp, yp = last_quadratic_cp
                else:
                    xp, yp = points[-2:]
                x0, y0 = points[-2:]
                xi, yi = x0 + (x0 - xp), y0 + (y0 - yp)
                last_quadratic_cp = (xi, yi)
                xn, yn = nums
                (
                    (_, _),
                    (x1, y1),
                    (x2, y2),
                    (_, _),
                ) = convert_quadratic_to_cubic_path((x0, y0), (xi, yi), (xn, yn))
                path.curveTo(x1, y1, x2, y2, xn, yn)

            # quadratic bezier, relative
            elif op == "q":
                x0, y0 = points[-2:]
                x1, y1, xn, yn = nums
                x1, y1, xn, yn = x0 + x1, y0 + y1, x0 + xn, y0 + yn
                last_quadratic_cp = (x1, y1)
                (_, _), (x1, y1), (x2, y2), (_, _) = convert_quadratic_to_cubic_path(
                    (x0, y0), (x1, y1), (xn, yn)
                )
                path.curveTo(x1, y1, x2, y2, xn, yn)
            elif op == "t":
                if last_quadratic_cp is not None:
                    xp, yp = last_quadratic_cp
                else:
                    xp, yp = points[-2:]
                x0, y0 = points[-2:]
                xn, yn = nums
                xn, yn = x0 + xn, y0 + yn
                xi, yi = x0 + (x0 - xp), y0 + (y0 - yp)
                last_quadratic_cp = (xi, yi)
                (
                    (_, _),
                    (x1, y1),
                    (x2, y2),
                    (_, _),
                ) = convert_quadratic_to_cubic_path((x0, y0), (xi, yi), (xn, yn))
                path.curveTo(x1, y1, x2, y2, xn, yn)

            # elliptical arc
            elif op in ("A", "a"):
                rx, ry, phi, fA, fS, x2, y2 = nums
                x1, y1 = points[-2:]
                if op == "a":
                    x2 += x1
                    y2 += y1
                if abs(rx) <= 1e-10 or abs(ry) <= 1e-10:
                    path.lineTo(x2, y2)
                else:
                    bp = bezier_arc_from_end_points(
                        x1, y1, rx, ry, phi, int(fA), int(fS), x2, y2
                    )
                    for _, _, x1, y1, x2, y2, xn, yn in bp:
                        path.curveTo(x1, y1, x2, y2, xn, yn)

            # close path
            elif op in ("Z", "z"):
                path.closePath()

            else:
                logger.debug("Suspicious path operator: %s", op)

            if op not in ("Q", "q", "T", "t"):
                last_quadratic_cp = None
            lastop = op

        gr = Group()
        self.applyStyleOnShape(path, node)

        if path.operators and path.operators[-1] != _CLOSEPATH:
            unclosed_subpath_pointers.append(len(path.operators))

        if unclosed_subpath_pointers and path.fillColor is not None:
            # ReportLab doesn't fill unclosed paths, so we are creating a copy
            # of the path with all subpaths closed, but without stroke.
            # https://bitbucket.org/rptlab/reportlab/issues/99/
            closed_path = NoStrokePath(copy_from=path)
            # Build the new operators in one pass, as an insert per subpath is
            # quadratic in the number of subpaths. The pointers are increasing.
            operators = path.operators
            closed_operators = []
            start = 0
            for pointer in unclosed_subpath_pointers:
                closed_operators.extend(operators[start:pointer])
                closed_operators.append(_CLOSEPATH)
                start = pointer
            closed_operators.extend(operators[start:])
            closed_path.operators = closed_operators
            gr.add(closed_path)
            path.fillColor = None

        gr.add(path)
        return gr

    def convertImage(self, node: Any) -> Any:
        """Convert an SVG <image> element to a ReportLab Image."""
        x, y, width, height = self.convert_length_attrs(
            node, "x", "y", "width", "height"
        )
        image = node._resolved_target
        image_width = image_height = 0
        if image:
            if isinstance(image, str):
                # An image file is kept as its path; its header has the size
                try:
                    with PILImage.open(image) as opened:
                        image_width, image_height = opened.size
                except (OSError, PILImage.DecompressionBombError):
                    logger.warning("Unable to read the size of the image %s", image)
            else:
                image_width, image_height = image.size

        # If the width and/or height were not set then the image size
        # needs to be used as a fallback
        if (not width or not height) and image:
            if image_width and image_height:
                if width and not height:
                    height = width * image_height / image_width
                elif height and not width:
                    width = height * image_width / image_height
                else:
                    width = image_width
                    height = image_height

        # The image is fitted into its viewport as preserveAspectRatio says, by
        # default centered and as large as it fits without being distorted
        viewport = (x, y, width, height)
        par = re.fullmatch(
            r"(none|x(?:Min|Mid|Max)Y(?:Min|Mid|Max))(?:\s+(meet|slice))?",
            node.getAttribute("preserveAspectRatio").strip(),
        )
        # An invalid value is ignored: the default is xMidYMid meet
        align = par.group(1) if par else "xMidYMid"
        slice_ = par is not None and par.group(2) == "slice"
        if align != "none" and image_width and image_height and width and height:
            scale = (max if slice_ else min)(width / image_width, height / image_height)
            free_x = width - image_width * scale
            free_y = height - image_height * scale
            if "xMin" not in align:
                x += free_x if "xMax" in align else free_x / 2
            if "YMin" not in align:
                y += free_y if "YMax" in align else free_y / 2
            width, height = image_width * scale, image_height * scale

        image = Image(x, y + height, width, height, image)

        group = Group(image)
        group.translate(0, (y + height) * 2)
        group.scale(1, -1)
        if slice_ and (width > viewport[2] or height > viewport[3]):
            # What is outside of the viewport is not drawn
            vx, vy, vw, vh = viewport
            clip = ClippingPath()
            clip.moveTo(vx, vy)
            clip.lineTo(vx + vw, vy)
            clip.lineTo(vx + vw, vy + vh)
            clip.lineTo(vx, vy + vh)
            clip.closePath()
            clipped = Group()
            clipped.add(clip)
            clipped.add(group)
            return clipped
        return group

    def applyTransformOnGroup(self, transform: str, group: Any) -> None:
        """Apply an SVG transformation to a ReportLab Group.

        Args:
            transform: The SVG transform attribute string.
            group: The ReportLab Group to apply the transform to.
        """
        tr = self.attrConverter.convertTransform(transform)
        for op, values in tr:
            if op == "scale":
                if not isinstance(values, tuple):
                    values = (values, values)
                group.scale(*values)
            elif op == "translate":
                if isinstance(values, (int, float)):
                    # From the SVG spec: If <ty> is not provided, it is assumed to
                    # be zero.
                    values = values, 0
                group.translate(*values)
            elif op == "rotate":
                if not isinstance(values, tuple) or len(values) == 1:
                    group.rotate(values)
                elif len(values) == 3:
                    angle, cx, cy = values
                    group.translate(cx, cy)
                    group.rotate(angle)
                    group.translate(-cx, -cy)
            elif op == "skewX":
                group.skew(values, 0)
            elif op == "skewY":
                group.skew(0, values)
            elif op == "matrix" and len(values) == 6:  # type: ignore
                group.transform = mmult(group.transform, values)
            else:
                logger.debug("Ignoring transform: %s %s", op, values)

    def applyStyleOnShape(
        self,
        shape: Any,
        node: Any,
        only_explicit: bool = False,
    ) -> None:
        """Apply styles from an SVG node to a ReportLab shape.

        Args:
            shape: The ReportLab shape to apply styles to.
            node: The lxml node to get style attributes from.
            only_explicit: If True, only apply explicitly defined attributes.
        """
        # RLG-specific: all RLG shapes
        """Apply style attributes of a sequence of nodes to an RL shape."""

        # tuple format: (svgAttributes, rlgAttr, converter, default)
        mappingN = (
            (["fill"], "fillColor", "convertColor", ["black"]),
            (["fill-opacity"], "fillOpacity", "convertOpacity", [1]),
            (["fill-rule"], "fillMode", "convertFillRule", ["nonzero"]),
            (["stroke"], "strokeColor", "convertColor", ["none"]),
            (["stroke-width"], "strokeWidth", "convertStrokeWidth", ["1"]),
            (["stroke-opacity"], "strokeOpacity", "convertOpacity", [1]),
            (["stroke-linejoin"], "strokeLineJoin", "convertLineJoin", ["0"]),
            (["stroke-linecap"], "strokeLineCap", "convertLineCap", ["0"]),
            (["stroke-dasharray"], "strokeDashArray", "convertDashArray", ["none"]),
        )
        mappingF = (
            (
                ["font-family", "font-weight", "font-style"],
                "fontName",
                "convertFontFamily",
                [DEFAULT_FONT_NAME, DEFAULT_FONT_WEIGHT, DEFAULT_FONT_STYLE],
            ),
            (["text-anchor"], "textAnchor", "id", ["start"]),
        )

        if shape.__class__ == Group:
            # Recursively apply style on Group subelements
            for subshape in shape.contents:
                self.applyStyleOnShape(subshape, node, only_explicit=only_explicit)
            return

        ac = self.attrConverter
        for mapping in (mappingN, mappingF):
            if shape.__class__ != String and mapping == mappingF:
                continue
            for svgAttrNames, rlgAttr, func, defaults in mapping:
                svgAttrValues = []
                for index, svgAttrName in enumerate(svgAttrNames):
                    svgAttrValue = ac.findAttr(node, svgAttrName)
                    if svgAttrValue == "":
                        if only_explicit:
                            continue
                        if (
                            svgAttrName == "fill-opacity"
                            and getattr(shape, "fillColor", None) is not None
                            and getattr(shape.fillColor, "alpha", 1) != 1
                        ):
                            svgAttrValue = shape.fillColor.alpha
                        elif (
                            svgAttrName == "stroke-opacity"
                            and getattr(shape, "strokeColor", None) is not None
                            and getattr(shape.strokeColor, "alpha", 1) != 1
                        ):
                            svgAttrValue = shape.strokeColor.alpha
                        else:
                            svgAttrValue = defaults[index]  # type: ignore
                    svgAttrValue = _without_important(svgAttrValue)
                    if isinstance(svgAttrValue, str):
                        # In "url(#id) blue" the color is painted if the
                        # reference cannot be, and a gradient replaces it later
                        fallback = _URL_FALLBACK_RE.match(svgAttrValue.strip())
                        if fallback:
                            svgAttrValue = fallback.group(2)
                    # CSS keywords are case-insensitive: "currentcolor", "CurrentColor".
                    if (
                        isinstance(svgAttrValue, str)
                        and svgAttrValue.lower() == "currentcolor"
                    ):
                        # the color property may be !important too; without one it is
                        # black, the default of browsers, for stroke as for fill
                        svgAttrValue = _current_color(ac, node)
                    if svgAttrName in ("fill", "stroke"):
                        svgAttrValue = _valid_paint(
                            ac, node, svgAttrName, svgAttrValue, defaults[index]
                        )
                    svgAttrValues.append(svgAttrValue)
                try:
                    meth = getattr(ac, func)
                    setattr(shape, rlgAttr, meth(*svgAttrValues))
                except (AttributeError, KeyError, ValueError) as exc:
                    exc_type = type(exc).__name__
                    logger.debug(
                        "applyStyleOnShape setattr({},{!r},{}(*{!r}))"
                        " caused {} exception".format(
                            shape.__class__.__name__,
                            rlgAttr,
                            meth.__name__,
                            svgAttrValues,
                            exc_type,
                        )
                    )
        dash_array = getattr(shape, "strokeDashArray", None)
        if dash_array and shape.__class__ != String:
            offset = ac.findAttr(node, "stroke-dashoffset")
            if offset != "" or not only_explicit:
                try:
                    phase = ac.convertDashOffset(_without_important(offset or "0"))
                except (AttributeError, KeyError, ValueError):
                    # An invalid offset is ignored, as in browsers
                    logger.warning("Ignoring invalid stroke-dashoffset=%r", offset)
                    phase = 0
                # The pattern repeats, and a negative offset moves it backwards.
                phase %= sum(dash_array)
                if phase:
                    shape.strokeDashArray = [phase, dash_array]
        if shape.__class__ == String and not (
            only_explicit and ac.findAttr(node, "font-size") == ""
        ):
            # User units: the viewport group already applies PX_TO_PT.
            try:
                shape.fontSize = ac.findFontSize(node)
            except ValueError:
                logger.debug("Ignoring invalid font-size on %s", node_name(node))
        if not only_explicit:
            opacity = ac.findOpacity(node)
            if opacity != 1:
                if getattr(shape, "fillOpacity", None) is not None:
                    shape.fillOpacity *= opacity
                if getattr(shape, "strokeOpacity", None) is not None:
                    shape.strokeOpacity *= opacity
        if getattr(shape, "fillOpacity", None) is not None and shape.fillColor:
            shape.fillColor.alpha = shape.fillOpacity
        elif shape.__class__ == String and shape.fillColor and not only_explicit:
            # A string has no fillOpacity, so the opacity goes in the alpha of its color
            try:
                alpha = ac.convertOpacity(
                    _without_important(ac.findAttr(node, "fill-opacity") or "1")
                )
            except (AttributeError, KeyError, ValueError):
                alpha = 1
            # A value that is not finite is invalid, so it is ignored as in browsers
            group_opacity = ac.findOpacity(node)
            alpha = alpha if math.isfinite(alpha) else 1
            alpha *= group_opacity if math.isfinite(group_opacity) else 1
            if alpha != 1:
                shape.fillColor.alpha = alpha * getattr(shape.fillColor, "alpha", 1)
        if (getattr(shape, "strokeWidth", None) or 0) < 0:
            # A negative stroke-width is invalid, so the value of the parent is used
            # as in browsers, and PDF does not allow a negative line width
            width: Union[float, list[float]] = 1
            ancestor = getattr(node, "parent", None)
            while ancestor is not None:
                inherited = ac.findAttr(ancestor, "stroke-width")
                if not inherited:
                    break
                try:
                    candidate = ac.convertStrokeWidth(_without_important(inherited))
                except ValueError:
                    candidate = -1
                if isinstance(candidate, float) and candidate >= 0:
                    width = candidate
                    break
                ancestor = getattr(ancestor, "parent", None)
            logger.warning("Ignoring a negative stroke-width")
            shape.strokeWidth = width
        if getattr(shape, "strokeWidth", None) == 0:
            # Quoting from the PDF 1.7 spec:
            # A line width of 0 denotes the thinnest line that can be rendered at
            # device resolution: 1 device pixel wide. However, some devices cannot
            # reproduce 1-pixel lines, and on high-resolution devices, they are
            # nearly invisible. Since the results of rendering such zero-width
            # lines are device-dependent, their use is not recommended.
            shape.strokeColor = None

    def shapeToPath(
        self,
        shape: SolidShape,
        transform: Optional[tuple[float, float, float, float, float, float]] = None,
    ) -> Optional[Path]:
        """
        Convert a solid shape into path.

        Not all shapes can be perfectly represented with bézier curves
        so the path may be a close approximation with a margin of error.
        """
        if not shape:
            return None

        path = Path()

        # Approximation constant for circle to cubic bezier = 4/3 * tan(pi/8)
        bc = 0.552284749830793

        if isinstance(shape, Rect):
            x = shape.x
            y = shape.y
            width = shape.width
            height = shape.height
            rx = shape.rx
            ry = shape.ry

            if rx == 0 or ry == 0:
                # Basic rectangle, exact shape
                path.moveTo(x, y)
                path.lineTo(x + width, y)
                path.lineTo(x + width, y + height)
                path.lineTo(x, y + height)
                path.closePath()
            else:
                # Rounded corners, need to approximate the corner curves
                dx = rx * bc
                dy = ry * bc

                # Bottom-left corner arc start
                path.moveTo(x + rx, y)

                # Bottom edge + bottom-right corner
                path.lineTo(x + width - rx, y)
                path.curveTo(
                    x + width - rx + dx, y, x + width, y + ry - dy, x + width, y + ry
                )

                # Right edge + top-right corner
                path.lineTo(x + width, y + height - ry)
                path.curveTo(
                    x + width,
                    y + height - ry + dy,
                    x + width - rx + dx,
                    y + height,
                    x + width - rx,
                    y + height,
                )

                # Top edge + top-left corner
                path.lineTo(x + rx, y + height)
                path.curveTo(
                    x + rx - dx, y + height, x, y + height - ry + dy, x, y + height - ry
                )

                # Left edge + bottom-left corner
                path.lineTo(x, y + ry)
                path.curveTo(x, y + ry - dy, x + rx - dx, y, x + rx, y)

                path.closePath()

        elif isinstance(shape, Circle) or isinstance(shape, Ellipse):
            if isinstance(shape, Circle):
                rx = shape.r
                ry = shape.r
            else:
                rx = shape.rx
                ry = shape.ry

            cx = shape.cx
            cy = shape.cy
            dx = rx * bc
            dy = ry * bc

            path.moveTo(cx + rx, cy)

            # Lower-right
            path.curveTo(
                cx + rx,
                cy - dy,
                cx + dx,
                cy - ry,
                cx,
                cy - ry,
            )

            # Lower-left
            path.curveTo(
                cx - dx,
                cy - ry,
                cx - rx,
                cy - dy,
                cx - rx,
                cy,
            )

            # Upper-left
            path.curveTo(
                cx - rx,
                cy + dy,
                cx - dx,
                cy + ry,
                cx,
                cy + ry,
            )

            # Upper-right
            path.curveTo(
                cx + dx,
                cy + ry,
                cx + rx,
                cy + dy,
                cx + rx,
                cy,
            )

            path.closePath()

        elif isinstance(shape, (Polygon, PolyLine)):
            if len(shape.points) >= 2:
                path.moveTo(shape.points[0], shape.points[1])

            for i in range(2, len(shape.points), 2):
                path.lineTo(shape.points[i], shape.points[i + 1])

            path.closePath()

        elif isinstance(shape, Path):
            path = shape.copy()

        else:
            # Unsupported shape conversion
            return None

        # Preserve fill rule and other shape properties
        copy_shape_properties(shape, path)

        # Bake in the transform so it can be used with clipping paths
        if transform:
            a, b, c, d, e, f = transform
            for i in range(0, len(path.points), 2):
                x, y = path.points[i], path.points[i + 1]
                path.points[i] = a * x + c * y + e
                path.points[i + 1] = b * x + d * y + f

        return path


def svg2rlg(
    path: SVGSource,
    resolve_entities: bool = False,
    **kwargs: Any,
) -> Optional[Drawing]:
    """Convert an SVG file to a ReportLab Drawing object.

    Args:
        path: A file path, file-like object, or pathlib.Path to the SVG file.
        resolve_entities: Whether to resolve XML entities (default False).
        **kwargs: Additional keyword arguments for the SvgRenderer, notably
            external_reference_root: a trusted directory outside of which
            external <image>/<use> references are refused. Set it when the SVG
            comes from an untrusted source.

    Returns:
        A ReportLab Drawing object, or None if the file cannot be processed.
    """
    if isinstance(path, pathlib.Path):
        path = str(path)

    if isinstance(path, str) and os.path.splitext(path)[1].lower() == ".svgz":
        with gzip.open(path, "rb") as source:
            svg_root = load_svg_file(
                cast(IO[bytes], _UnpackLimit(source, MAX_SVGZ_BYTES)),
                resolve_entities=resolve_entities,
            )
    elif isinstance(path, gzip.GzipFile):
        svg_root = load_svg_file(
            cast(IO[bytes], _UnpackLimit(path, MAX_SVGZ_BYTES)),
            resolve_entities=resolve_entities,
        )
    else:
        svg_root = load_svg_file(path, resolve_entities=resolve_entities)
    if svg_root is None:
        return None

    # convert to a RLG drawing
    svgRenderer = SvgRenderer(path, **kwargs)
    drawing = svgRenderer.render(svg_root)

    return drawing


def nudge_points(points: list[float]) -> None:
    """Nudge the first coordinate if all coordinate pairs are identical.

    This is a workaround for a ReportLab issue where shapes of size zero
    are not rendered, even if they have a visible stroke.

    Args:
        points: A list of coordinates [x1, y1, x2, y2, ...].
    """
    if not points:
        return
    if len(points) < 4:
        return
    x = points[0]
    y = points[1]
    for i in range(2, len(points) - 1, 2):
        if x != points[i] or y != points[i + 1]:
            break
    else:
        # All points were identical, so we nudge.
        points[0] *= 1.0000001


def _is_gzip_file(path: str) -> bool:
    """Tell whether a file starts with the magic bytes of a gzip file."""
    try:
        with open(path, "rb") as source:
            return source.read(2) == b"\x1f\x8b"
    except (OSError, ValueError):
        return False


def load_svg_file(path: SVGSource, resolve_entities: bool = False) -> Optional[Any]:
    """Load an SVG file and return the root lxml node.

    Args:
        path: A file path or file-like object for the SVG file.
        resolve_entities: Whether to resolve XML entities.

    Returns:
        The root lxml node of the SVG document, or None on failure.
    """
    parser = etree.XMLParser(
        remove_comments=True, recover=True, resolve_entities=resolve_entities
    )
    if isinstance(path, os.PathLike):
        path = os.fspath(path)
    try:
        if isinstance(path, str) and _is_gzip_file(path):
            # libxml2 unpacks a gzip file whatever its name, so it is limited
            # whatever its name, as a .svgz file is
            with gzip.open(path, "rb") as source:
                doc = etree.parse(
                    cast(IO[bytes], _UnpackLimit(source, MAX_SVGZ_BYTES)),
                    parser=parser,
                )
        else:
            doc = etree.parse(path, parser=parser)
        svg_root = doc.getroot()
    except Exception as exc:
        logger.error("Failed to load input file! (%s)", exc)
        return None
    else:
        return svg_root


def _oklab_color(keyword: str) -> Optional[colors.Color]:
    """Convert oklab(L a b) and oklch(L C H), with an optional "/ A", to sRGB.

    CSS Color 4: L is a number from 0 to 1 or a percentage, a, b and C are numbers
    or percentages of 0.4, H is a hue with an optional angle unit, and "none" is 0.
    L is clamped to [0, 1] and C to 0 or more, as CSS does when parsing. An L of 0
    or 1 is black or white, as in CSS gamut mapping; other colors are converted to
    sRGB with the matrices of Björn Ottosson, then clipped. Return None if the value
    cannot be read.
    https://www.w3.org/TR/css-color-4/#specifying-oklab-oklch
    """
    function, _, rest = keyword.partition("(")
    body, _, alpha = rest[:-1].partition("/")
    parts = body.split()
    if len(parts) != 3:
        return None

    def number(value: str, percent_of: float) -> float:
        if value == "none":
            return 0.0
        if value.endswith("%"):
            return float(value[:-1]) / 100 * percent_of
        return float(value)

    try:
        lightness = min(max(number(parts[0], 1), 0.0), 1.0)
        if function == "oklab":
            a, b = number(parts[1], 0.4), number(parts[2], 0.4)
        else:
            chroma = max(number(parts[1], 0.4), 0.0)
            hue = 0.0
            if parts[2] != "none":
                unit = next(
                    (u for u in _DEGREES_PER_ANGLE_UNIT if parts[2].endswith(u)), ""
                )
                hue = float(parts[2][: len(parts[2]) - len(unit)])
                hue *= _DEGREES_PER_ANGLE_UNIT.get(unit, 1.0)
            a = chroma * math.cos(math.radians(hue))
            b = chroma * math.sin(math.radians(hue))
        opacity = min(max(number(alpha.strip(), 1), 0.0), 1.0) if alpha else 1.0
    except ValueError:
        return None
    if not all(map(math.isfinite, (lightness, a, b, opacity))):
        return None

    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (
        4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
        -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
        -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_,
    )

    def srgb(channel: float) -> float:
        channel = min(max(channel, 0.0), 1.0)
        if channel <= 0.0031308:
            return 12.92 * channel
        return 1.055 * math.pow(channel, 1 / 2.4) - 0.055

    if lightness in (0.0, 1.0):
        return colors.Color(lightness, lightness, lightness, opacity)
    return colors.Color(*(srgb(channel) for channel in linear), opacity)


def _legacy_color_function(keyword: str) -> str:
    """Write an rgb() or hsl() color the way that ReportLab can read it.

    CSS Color 4 allows spaces between the three values, with the alpha after a
    "/", an alpha in any of the two forms, and rgb() or rgba() with or without
    an alpha. ReportLab needs commas, a number as the alpha, and the "a" only
    with an alpha. Any other value is returned as it is.
    https://www.w3.org/TR/css-color-4/#rgb-functions
    """
    match = _RGB_HSL_RE.fullmatch(keyword)
    if match is None:
        return keyword
    function, body = match.groups()
    if "," in body:
        parts = [part.strip() for part in body.split(",")]
    else:
        values, slash, alpha = body.partition("/")
        parts = values.split()
        if len(parts) != 3:
            return keyword
        if slash:
            parts.append(alpha.strip())
    if len(parts) == 4:
        alpha = parts[3]
        try:
            opacity = float(alpha[:-1]) / 100 if alpha.endswith("%") else float(alpha)
        except ValueError:
            return keyword
        parts[3] = f"{min(max(opacity, 0.0), 1.0):g}"
        function += "a"
    return f"{function}({','.join(parts)})"


def _hwb_color(keyword: str) -> Optional[colors.Color]:
    """Convert hwb(H W B), with an optional "/ A", to sRGB.

    CSS Color 4: H is a hue with an optional angle unit, W and B are the whiteness
    and blackness, percentages or numbers from 0 to 100, and A is a number from 0 to
    1 or a percentage; all are clamped, and "none" is 0. When W and B add up to 100%
    or more the color is the gray W / (W + B), else it is the fully saturated color
    of the hue, mixed with W of white and B of black. Return None if the value
    cannot be read.
    https://www.w3.org/TR/css-color-4/#the-hwb-notation
    """
    body, _, alpha = keyword[len("hwb(") : -1].partition("/")
    parts = body.split()
    if len(parts) != 3:
        return None

    def fraction(value: str, whole: float) -> float:
        if value == "none":
            return 0.0
        if value.endswith("%"):
            return min(max(float(value[:-1]) / 100, 0.0), 1.0)
        return min(max(float(value) / whole, 0.0), 1.0)

    try:
        hue = 0.0
        if parts[0] != "none":
            unit = next(
                (u for u in _DEGREES_PER_ANGLE_UNIT if parts[0].endswith(u)), ""
            )
            hue = float(parts[0][: len(parts[0]) - len(unit)])
            hue *= _DEGREES_PER_ANGLE_UNIT.get(unit, 1.0)
        whiteness, blackness = fraction(parts[1], 100), fraction(parts[2], 100)
        opacity = fraction(alpha.strip(), 1) if alpha else 1.0
    except ValueError:
        return None
    if not all(map(math.isfinite, (hue, whiteness, blackness, opacity))):
        return None

    if whiteness + blackness >= 1:
        gray = whiteness / (whiteness + blackness)
        return colors.Color(gray, gray, gray, opacity)
    red, green, blue = colorsys.hls_to_rgb(hue % 360 / 360, 0.5, 1.0)
    scale = 1 - whiteness - blackness
    return colors.Color(
        red * scale + whiteness,
        green * scale + whiteness,
        blue * scale + whiteness,
        opacity,
    )


def _first_css_argument(arguments: str) -> str:
    """Return the first of comma-separated CSS arguments, as in "rgb(1, 2, 3), red"."""
    depth = 0
    for index, character in enumerate(arguments):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == "," and depth == 0:
            return arguments[:index].strip()
    return arguments.strip()


def node_name(node: Any) -> Optional[str]:
    """Return the name of an lxml node without the namespace prefix.

    Args:
        node: The lxml node.

    Returns:
        The node name as a string, or None if the node is invalid.
    """
    try:
        return cast(str, node.tag.split("}")[-1])
    except AttributeError:
        return None


def _display_of(node: Any, attr_converter: Any) -> str:
    """Return the 'display' value of a node, from its attribute or its style."""
    # The cascade of the style sheets and the style attribute is in the attributes.
    attr_converter._applyStyleRules(node)
    return node.getAttribute("display").strip()


def _is_inside_text_path(node: Any, text_node: Any) -> bool:
    """Tell whether a node is a <textPath> or lies within one in a <text> node."""
    while node is not None and node is not text_node:
        if node_name(node) == "textPath":
            return True
        node = node.parent
    return False


def iter_text_node(node: Any, preserve_space: bool, level: int = 0) -> Any:
    """Recursively iterate through a text node and its children.

    This generator yields the node, its text, and its tail text, handling
    whitespace according to the 'xml:space' attribute.

    Args:
        node: The lxml node to start iteration from.
        preserve_space: Whether to preserve whitespace.
        level: The current recursion level.

    Yields:
        A tuple of (node, text, is_tail).
    """
    level0 = level == 0
    text = (
        clean_text(
            node.text,
            preserve_space,
            strip_start=level0,
            strip_end=(level0 and len(node.getchildren()) == 0),
        )
        if node.text
        else None
    )

    yield node, text, False

    for child in node.iter_children():
        yield from iter_text_node(child, preserve_space, level=level + 1)

    if level > 0:  # We are not interested by tail of main node.
        strip_end = level <= 1 and node.getnext() is None
        tail = (
            clean_text(node.tail, preserve_space, strip_end=strip_end)
            if node.tail
            else None
        )
        if tail not in (None, ""):
            yield node.parent, tail, True


def clean_text(
    text: Optional[str],
    preserve_space: bool,
    strip_start: bool = False,
    strip_end: bool = False,
) -> Optional[str]:
    """Clean text content according to SVG whitespace handling rules.

    Args:
        text: The text content to clean.
        preserve_space: Whether to preserve whitespace.
        strip_start: Whether to strip leading whitespace.
        strip_end: Whether to strip trailing whitespace.

    Returns:
        The cleaned text, or None if the input was None.
    """
    if text is None:
        return None
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
    if not preserve_space:
        if strip_start:
            text = text.lstrip()
        if strip_end:
            text = text.rstrip()
        while "  " in text:
            text = text.replace("  ", " ")
    return text


def copy_shape_properties(source_shape: Any, dest_shape: Any) -> None:
    """Copy properties from one ReportLab shape to another.

    Args:
        source_shape: The shape to copy properties from.
        dest_shape: The shape to copy properties to.
    """
    for prop, val in source_shape.getProperties().items():
        try:
            setattr(dest_shape, prop, val)
        except AttributeError:
            pass
