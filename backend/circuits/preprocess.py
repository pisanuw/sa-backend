"""Normalise uploads before they reach the vision model.

Phone photos arrive rotated and oversized; slide photos are low contrast. We fix
orientation, cap the longest side (larger images cost more and are downscaled by
the model anyway) and stretch contrast a little, then re-encode as PNG.
"""

import io

from PIL import Image, ImageOps, UnidentifiedImageError


# A small file can still decode into a huge bitmap; refuse it before decoding.
MAX_PIXELS = 40_000_000


class ImageError(ValueError):
    pass


def preprocess_image(data: bytes, max_side: int) -> bytes:
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:
            raise ImageError("The image has too many pixels. Use one under 40 megapixels.")
        img.load()
    except Image.DecompressionBombError as e:
        raise ImageError("The image has too many pixels. Use one under 40 megapixels.") from e
    except (UnidentifiedImageError, OSError) as e:
        raise ImageError("The file is not a readable image. Use PNG, JPEG, WebP or GIF.") from e

    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        # Flatten transparency onto white so transparent PNG exports don't turn black.
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        img = background
    else:
        img = img.convert("RGB")

    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=1)

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()
