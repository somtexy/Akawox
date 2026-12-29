"""Profile-picture validation + processing (v8).

Uploaded pictures are verified with Pillow, EXIF-rotated, centre-cropped to a
square and resized to 512x512 JPEG, so the round avatar never stretches on
mobile or desktop. Originals are not kept (smaller storage, no EXIF GPS data).
"""
import io, uuid
from django.conf import settings
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_BYTES = getattr(settings, "AVATAR_MAX_BYTES", 5 * 1024 * 1024)
SIZE = 512

def process_avatar(upload, user_id):
    """Return a ContentFile (512x512 JPEG) or raise ValueError with a
    user-friendly message."""
    if upload is None:
        raise ValueError("Choose a picture first.")
    if upload.size > MAX_BYTES:
        raise ValueError("Picture is too large. Maximum size is 5 MB.")
    try:
        img = Image.open(upload)
        img.verify()
        upload.seek(0)
        img = Image.open(upload)
    except (UnidentifiedImageError, OSError, ValueError):
        raise ValueError("That file is not a valid image. Use a JPG, PNG or WebP picture.")
    if img.format not in ALLOWED_FORMATS:
        raise ValueError("Use a JPG, PNG or WebP picture.")
    if img.width < 64 or img.height < 64:
        raise ValueError("Picture is too small. Use an image at least 64x64 pixels.")
    img = ImageOps.exif_transpose(img).convert("RGB")
    img = ImageOps.fit(img, (SIZE, SIZE), method=Image.LANCZOS)  # centre-crop square
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88, optimize=True)
    return ContentFile(buf.getvalue(), name=f"user_{user_id}_{uuid.uuid4().hex[:12]}.jpg")
