"""Validation and processing for new per-event speaker photos."""

from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.base import File
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.translation import gettext_lazy as _
from PIL import Image, ImageOps, UnidentifiedImageError


SPEAKER_PHOTO_VERSION = 1
PROCESSED_PHOTO_HEADER = 'eventyay_processed_photo'
MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000
MIN_SIDE = 600
MAX_SIDE = 1200

PHOTO_HELP = _(
    'Upload a photo of at least 600 × 600 pixels. For best quality, we recommend 1200 × 1200 pixels or higher. '
    'Choose a close crop of your face and shoulders. Supported formats: JPG, PNG and WebP. Maximum file size: 10 MB.'
)
TOO_LARGE = _('This photo exceeds the 10 MB upload limit. Please choose a smaller file.')
TOO_MANY_PIXELS = _(
    'This photo exceeds the maximum supported resolution of 40 megapixels. Please choose a smaller image.'
)
TOO_SMALL = _(
    'This photo is too small (%(width)d × %(height)d pixels). The shorter side must be at least 600 pixels. '
    'Please choose a higher-resolution photo.'
)
UNSUPPORTED = _('Please upload a JPG, PNG or WebP photo.')
ANIMATED = _('Animated images are not supported. Please upload a still photo.')
INVALID_PHOTO = _('This photo could not be processed. Please choose another image.')
INVALID_CROP = _('Please select a square area within the photo using whole pixel coordinates.')
SMALL_CROP = _('The selected area is too small. Please select an area of at least 600 × 600 pixels.')


def crop_box(width: int, height: int, crop: object) -> tuple[int, int, int, int]:
    if crop is None:
        side = min(width, height)
        x, y = (width - side) // 2, (height - side) // 2
    else:
        keys = ('x', 'y', 'width', 'height')
        if not isinstance(crop, dict) or crop.keys() != set(keys) or any(type(crop[k]) is not int for k in keys):
            raise ValidationError(INVALID_CROP)
        x, y, side = crop['x'], crop['y'], crop['width']
        if side != crop['height'] or min(x, y) < 0 or x + side > width or y + side > height:
            raise ValidationError(INVALID_CROP)
        if side < MIN_SIDE:
            raise ValidationError(SMALL_CROP)
    return x, y, x + side, y + side


def prepare_speaker_photo(upload: File, crop: object = None) -> SimpleUploadedFile:
    """Crop in EXIF-oriented original pixels and encode once without source metadata."""
    if upload.size > MAX_BYTES:
        raise ValidationError(TOO_LARGE)

    try:
        upload.seek(0)
        data = upload.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValidationError(TOO_LARGE)
        with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValidationError(TOO_MANY_PIXELS)
            if getattr(image, 'is_animated', False):
                raise ValidationError(ANIMATED)
            # Check PNG chunk checksums as well as decoding the pixel data below.
            image.verify()

        with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as image:
            ImageOps.exif_transpose(image, in_place=True)
            if min(image.size) < MIN_SIDE:
                raise ValidationError(TOO_SMALL, params={'width': image.width, 'height': image.height})
            lossless = image.format == 'PNG'
            square = image.crop(crop_box(image.width, image.height, crop))

        square.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        output = BytesIO()
        square.save(output, 'WEBP', quality=92, lossless=lossless)
    except Image.DecompressionBombError as exc:
        raise ValidationError(TOO_MANY_PIXELS) from exc
    except UnidentifiedImageError as exc:
        if data.startswith((b'\xff\xd8', b'\x89PNG', b'RIFF')):
            raise ValidationError(INVALID_PHOTO) from exc
        raise ValidationError(UNSUPPORTED) from exc
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError) as exc:
        raise ValidationError(INVALID_PHOTO) from exc
    return SimpleUploadedFile('speaker.webp', output.getvalue(), content_type='image/webp')
