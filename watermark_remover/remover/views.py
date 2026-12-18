import logging
import re
import threading
import time
import uuid

from django.conf import settings
from django.core.exceptions import SuspiciousOperation
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from PIL import Image

from .detection import ModelUnavailable
from .forms import ImageUploadForm
from .utils import process_image

logger = logging.getLogger(__name__)
_processing = threading.Lock()


def index(request):
    return render(request, "remover/index.html")


def cleanup():
    # Only expire application-generated pairs. Leave existing user files alone.
    cutoff = time.time() - settings.MEDIA_TTL_SECONDS
    for folder in (settings.UPLOAD_DIR, settings.OUTPUT_DIR):
        for path in folder.glob("wm_*.png"):
            if re.fullmatch(r"wm_[0-9a-f]{32}\.png", path.name):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not expire an old preview")


def publish(original, cleaned):
    name = f"wm_{uuid.uuid4().hex}.png"
    paths = [settings.UPLOAD_DIR / name, settings.OUTPUT_DIR / name]
    try:
        for image, path in zip((original, cleaned), paths):
            image.save(path, format="PNG", compress_level=3)
            with Image.open(path) as saved:
                if saved.size != original.size:
                    raise OSError("Incorrect preview size")
                saved.verify()
    except Exception:
        for path in paths:
            path.unlink(missing_ok=True)
        raise
    return [
        settings.MEDIA_URL + p.relative_to(settings.MEDIA_ROOT).as_posix()
        for p in paths
    ]


def error(message, code=400, status="processing_failed"):
    return JsonResponse({"status": status, "error": message}, status=code)


@csrf_exempt
def upload(request):
    """POST image, optional mode, regions (JSON pixel boxes) and detect_only."""
    if request.method != "POST":
        return error("POST only", 405)
    # Bound multipart overhead as well as checking the actual file in the form.
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return error("Invalid upload size.")
    if length > settings.MAX_IMAGE_BYTES + 64 * 1024:
        return error("File too large. Maximum size is 10 MB.", 413)
    # The existing fetch client sends no CSRF token. Reject foreign browser origins.
    origin = request.headers.get("Origin")
    if request.headers.get("Sec-Fetch-Site") == "cross-site" or (
        origin and origin != f"{request.scheme}://{request.get_host()}"
    ):
        return error("Cross-origin uploads are not allowed.", 403)
    if not _processing.acquire(blocking=False):
        return error("Another image is processing. Please retry shortly.", 429)
    try:
        cleanup()
        form = ImageUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return error(str(next(iter(form.errors.values()))[0]))
        data = form.cleaned_data
        cleaned, result = process_image(**data)
        if "error" in result:
            return JsonResponse(result, status=422)
        if cleaned is not None:
            result["original"], result["cleaned"] = publish(data["image"], cleaned)
        return JsonResponse(result)
    except ModelUnavailable:
        return error(
            "Verified YOLO11x watermark model unavailable. Use manual mode or restore the checkpoint.",
            503,
            "model_unavailable",
        )
    except (SuspiciousOperation, RecursionError):
        return error("Invalid or oversized upload.")
    except Exception:
        logger.exception("Image processing failed")
        return error(
            "Processing failed. Check the image and try a smaller selection.", 500
        )
    finally:
        _processing.release()
