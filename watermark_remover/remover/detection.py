"""Local checkpoints only. The request gate serializes access to cached models."""

import hashlib
import logging
import math
from functools import lru_cache

import torch
from django.conf import settings

logger = logging.getLogger(__name__)


class ModelUnavailable(Exception):
    pass


def verify(path, digest):
    with path.open("rb") as stream:
        checksum = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    if checksum.hexdigest() != digest:
        raise ModelUnavailable("Checkpoint checksum mismatch")


@lru_cache(maxsize=1)
def load_detector(path, digest):
    try:
        verify(path, digest)
        from ultralytics import YOLO

        model = YOLO(str(path))
        if (
            model.task != "detect"
            or model.names != {0: "watermark"}
            or model.model.yaml.get("scale") != "x"
        ):
            raise ModelUnavailable("Expected single-class YOLO11x watermark detector")
        return model
    except Exception as exc:
        logger.warning("Detector initialization failed (%s)", type(exc).__name__)
        raise ModelUnavailable from exc


def get_model():
    path = settings.YOLO_MODEL_LOCAL_DIR / settings.YOLO_MODEL_FILENAME
    return load_detector(path, settings.YOLO_SHA256)


def valid_detections(rows, width, height, threshold):
    detections = []
    for x1, y1, x2, y2, score, label in rows:
        if label != 0 or not threshold <= score <= 1:
            continue
        if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            continue
        box = [math.floor(x1), math.floor(y1), math.ceil(x2), math.ceil(y2)]
        detections.append({"box": box, "confidence": score, "class": "watermark"})
    return detections


@torch.inference_mode()
def detect(rgb):
    detector = get_model()
    conf, iou, size = settings.YOLO_CONF, settings.YOLO_IOU, settings.YOLO_IMGSZ
    if not (0 < conf <= 1 and 0 < iou <= 1 and 320 <= size <= 1536):
        raise ValueError("Invalid YOLO settings")
    # Avoid magnifying small images beyond the detector's normal training size.
    size = min(size, max(640, math.ceil(max(rgb.shape[:2]) / 32) * 32))
    devices = ["cuda:0", "cpu"] if torch.cuda.is_available() else ["cpu"]
    for device in devices:
        try:
            result = detector.predict(
                source=rgb[:, :, ::-1].copy(),
                device=device,
                half=device != "cpu",
                conf=conf,
                iou=iou,
                imgsz=size,
                max_det=64,
                classes=[0],
                verbose=False,
                save=False,
                batch=1,
            )[0]
            if result.orig_shape != rgb.shape[:2]:
                raise RuntimeError("Unexpected detection dimensions")
            rows = result.boxes.data.cpu().tolist()
            return valid_detections(rows, rgb.shape[1], rgb.shape[0], conf)
        except (RuntimeError, ValueError):
            if device == "cpu":
                raise
            logger.warning("CUDA inference failed, retrying on CPU")
            detector.to("cpu").float()
            detector.predictor = None
            torch.cuda.empty_cache()
