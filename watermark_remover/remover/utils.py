"""Pipeline shared by automatic, manual and combined uploads."""

import cv2
import numpy as np
from django.conf import settings
from PIL import Image

from .detection import ModelUnavailable, detect
from .inpainting import build_mask, reconstruct

NO_DETECTION = "No watermark was automatically detected. You can manually select the watermark region to continue."


def process_image(image, mode, regions, detect_only):
    rgb = np.ascontiguousarray(image.convert("RGB"))
    states = ["image_uploaded"]
    detections = []
    warnings = []
    if mode != "manual":
        states.append("detecting_watermark")
        try:
            detections = detect(rgb)
        except ModelUnavailable:
            states.append("model_unavailable")
            if not regions:
                raise
            warnings.append("Detector unavailable. Only manual regions were processed.")
        else:
            states.append(
                "watermark_detected" if detections else "no_watermark_detected"
            )

    info = {
        "width": image.width,
        "height": image.height,
        "states": states,
        "detections": detections,
        "watermarks_found": len(detections),
        "regions": regions,
        "warnings": warnings,
        "mode": mode,
    }
    if not detections and not regions:
        states.append("manual_selection_required")
        return None, dict(info, error=NO_DETECTION, status=states[-1])
    if detect_only:
        return None, dict(info, status=states[-1])
    mask = build_mask(rgb.shape[:2], detections, regions, settings.MASK_DILATION)
    count = cv2.countNonZero(mask)
    if not count or count >= mask.size or count > 4_000_000:
        states.append("manual_selection_required")
        return None, dict(
            info,
            error="Select smaller regions with surrounding image context.",
            status=states[-1],
        )
    states.append("reconstructing_image")
    output, engine, warning = reconstruct(rgb, mask)
    if warning:
        warnings.append(warning)
    if np.array_equal(output, rgb):
        states.append("processing_failed")
        return None, dict(
            info,
            error="Reconstruction produced no change. Check the selected regions.",
            status=states[-1],
        )
    cleaned = Image.fromarray(output)
    if image.mode == "RGBA":
        cleaned.putalpha(image.getchannel("A"))
    states.append("reconstruction_completed")
    return cleaned, dict(info, engine=engine, masked_pixels=count, status=states[-1])
