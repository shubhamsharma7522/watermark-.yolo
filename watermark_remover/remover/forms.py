"""Validation for images the uploader owns or has permission to edit."""

import math
from pathlib import Path

from django import forms
from django.conf import settings
from PIL import Image, ImageOps

FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".bmp": "BMP",
    ".webp": "WEBP",
}


class ImageUploadForm(forms.Form):
    image = forms.FileField(error_messages={"required": "No image provided."})
    mode = forms.ChoiceField(
        required=False, choices=[(v, v) for v in ("auto", "manual", "combined")]
    )
    regions = forms.JSONField(required=False)
    detect_only = forms.BooleanField(required=False)

    def clean_image(self):
        file = self.cleaned_data["image"]
        if file.size > settings.MAX_IMAGE_BYTES:
            raise forms.ValidationError("File too large. Maximum size is 10 MB.")
        expected = FORMATS.get(Path(file.name).suffix.lower())
        if not expected:
            raise forms.ValidationError("Unsupported image format.")
        try:
            with Image.open(file, formats=[expected]) as image:
                if (
                    image.width * image.height > settings.MAX_IMAGE_PIXELS
                    or max(image.size) > 12000
                    or min(image.size) < 2
                ):
                    raise forms.ValidationError(
                        "Unsupported dimensions. Limit images to 24 MP and 12000 pixels per side."
                    )
                if getattr(image, "is_animated", False):
                    raise forms.ValidationError("Please upload a single still image.")
                mode = (
                    "RGBA"
                    if "A" in image.getbands() or "transparency" in image.info
                    else "RGB"
                )
                # Orient once so detector, user coordinates and saved pixels agree.
                result = ImageOps.exif_transpose(image).convert(mode)
                result.info.clear()
                return result
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            raise forms.ValidationError("Invalid, oversized or damaged image.") from exc

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        mode = data["mode"] or "auto"
        data["mode"] = mode
        regions = data.get("regions")
        if "regions" in self.data and not isinstance(regions, list):
            raise forms.ValidationError("Regions must be a JSON array.")
        if regions is None:
            regions = []
        if not isinstance(regions, list) or len(regions) > 64:
            raise forms.ValidationError("Supply a list of up to 64 rectangles.")
        if mode == "auto" and regions:
            raise forms.ValidationError(
                "Use manual or combined mode for selected regions."
            )
        if mode in ("manual", "combined") and not regions:
            raise forms.ValidationError("Select at least one region.")
        width, height = data["image"].size
        # Each rectangle is [left, top, right, bottom] in original pixels, end exclusive.
        for rect in regions:
            if (
                not isinstance(rect, list)
                or len(rect) != 4
                or any(type(n) not in (float, int) or not 0 <= n <= 12000 for n in rect)
            ):
                raise forms.ValidationError(
                    "Expected four finite pixel coordinates per region."
                )
            x1, y1, x2, y2 = rect
            if not (x1 < x2 <= width and y1 < y2 <= height):
                raise forms.ValidationError("Region is empty or outside the image.")
        data["regions"] = [
            [math.floor(x1), math.floor(y1), math.ceil(x2), math.ceil(y2)]
            for x1, y1, x2, y2 in regions
        ]
        return data
