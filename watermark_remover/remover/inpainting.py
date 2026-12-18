"""Native-resolution inpainting with bounded context and lossless compositing."""

import logging
from functools import lru_cache

import cv2
import numpy as np
import torch
from django.conf import settings

from .detection import ModelUnavailable, verify

logger = logging.getLogger(__name__)


def build_mask(shape, detections, regions, dilation):
    if not 0 <= dilation <= 32:
        raise ValueError("Invalid mask dilation")
    height, width = shape
    mask = np.zeros(shape, dtype=np.uint8)
    for item in detections:
        left, top, right, bottom = item["box"]
        # Long signatures often have ascenders and underlines outside the text box.
        h = bottom - top
        margin = min(48, h // 2) if right - left > 4 * h else 0
        mask[
            max(0, top - margin) : min(height, bottom + margin),
            max(0, left - margin) : min(width, right + margin),
        ] = 255
    for left, top, right, bottom in regions:
        mask[top:bottom, left:right] = 255
    if dilation:
        side = 2 * dilation + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (side, side))
        mask = cv2.dilate(mask, kernel)
    return mask


@lru_cache(maxsize=1)
def load_lama(path, digest):
    verify(path, digest)
    return torch.jit.load(str(path), map_location="cpu").eval()


def intervals(start, end, limit):
    # Each core has its own surrounding context, including across tile boundaries.
    core = 768
    for pos in range(start, end, core):
        stop = min(pos + core, end)
        yield pos, stop, max(0, pos - 112), min(limit, stop + 112)


@torch.inference_mode()
def lama(rgb, mask):
    model = load_lama(settings.LAMA_PATH, settings.LAMA_SHA256)
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    model.to(device)
    cleaned = rgb.copy()
    x, y, w, h = cv2.boundingRect(mask)
    for top, bottom, y0, y1 in intervals(y, y + h, rgb.shape[0]):
        for left, right, x0, x1 in intervals(x, x + w, rgb.shape[1]):
            if not mask[top:bottom, left:right].any():
                continue
            # The TorchScript model expects RGB and a binary channel, padded to 8.
            pads = ((0, (y0 - y1) % 8), (0, (x0 - x1) % 8))
            patch = np.pad(rgb[y0:y1, x0:x1], (*pads, (0, 0)), mode="symmetric")
            area = np.pad(mask[y0:y1, x0:x1], pads, mode="symmetric")
            image = (
                torch.from_numpy(patch).permute(2, 0, 1)[None].to(device).float() / 255
            )
            hole = torch.from_numpy(area)[None, None].to(device).float() / 255
            prediction = model(image, hole)
            if prediction.shape != image.shape or not torch.isfinite(prediction).all():
                raise RuntimeError("Invalid LaMa output")
            pixels = (
                prediction[0]
                .permute(1, 2, 0)
                .clamp(0, 1)
                .mul(255)
                .round()
                .byte()
                .cpu()
                .numpy()
            )
            cleaned[top:bottom, left:right] = pixels[
                top - y0 : bottom - y0, left - x0 : right - x0
            ]
    return cleaned


def reconstruct(rgb, mask):
    engine = settings.INPAINT_ENGINE
    if engine not in ("auto", "lama", "telea", "ns"):
        raise ValueError("Unknown inpainting engine")
    warning = None
    if engine == "auto":
        engine = "telea" if cv2.countNonZero(mask) < 1024 else "lama"
    if engine == "lama":
        try:
            result = lama(rgb, mask)
        except (
            ModelUnavailable,
            OSError,
            RuntimeError,
            ValueError,
            MemoryError,
            torch.jit.Error,
        ) as exc:
            logger.warning("LaMa unavailable (%s), using OpenCV", type(exc).__name__)
            warning = "LaMa unavailable. Used OpenCV Telea instead."
            engine = "telea"
        if warning and torch.cuda.is_available():
            load_lama.cache_clear()
            torch.cuda.empty_cache()
    if engine in ("telea", "ns"):
        method = cv2.INPAINT_TELEA if engine == "telea" else cv2.INPAINT_NS
        result = cv2.inpaint(rgb, mask, inpaintRadius=3, flags=method)
    if result.shape != rgb.shape or result.dtype != np.uint8:
        raise RuntimeError("Invalid reconstruction dimensions or type")
    # Blend only inside the mask. Never modify unselected pixels.
    if settings.MASK_DILATION >= 2:
        edge = cv2.erode(mask, np.ones((3, 3), np.uint8)) != mask
        if edge.any():
            result[edge] = cv2.addWeighted(result[edge], 0.5, rgb[edge], 0.5, 0)
    cv2.copyTo(rgb, cv2.bitwise_not(mask), result)
    return result, engine, warning
