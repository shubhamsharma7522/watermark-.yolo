import io
import json
import uuid
from pathlib import Path

import numpy as np
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from PIL import Image, ImageDraw

from .detection import get_model, valid_detections
from .inpainting import build_mask
from .utils import NO_DETECTION


def sample(boxes=(), size=(256, 128), alpha=False):
    image = Image.new("RGBA" if alpha else "RGB", size, "#245183")
    draw = ImageDraw.Draw(image, "RGBA")
    for x1, y1, x2, y2 in boxes:
        draw.rectangle((x1, y1, x2 - 1, y2 - 1), fill=(255, 255, 255, 130))
    return image


def upload(image):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return SimpleUploadedFile("test.png", buf.getvalue(), "image/png")


@override_settings(MASK_DILATION=0, INPAINT_ENGINE="telea")
class PipelineTests(SimpleTestCase):
    def setUp(self):
        root = settings.MEDIA_ROOT / ("test_" + uuid.uuid4().hex)
        folders = [root / "uploads", root / "outputs"]
        root.mkdir()
        self.addCleanup(root.rmdir)
        for folder in folders:
            folder.mkdir()
            self.addCleanup(folder.rmdir)
        self.addCleanup(self.remove_previews, folders)
        self.enterContext(
            override_settings(
                MEDIA_ROOT=root, UPLOAD_DIR=folders[0], OUTPUT_DIR=folders[1]
            )
        )

    @staticmethod
    def remove_previews(folders):
        for folder in folders:
            for path in folder.glob("wm_*.png"):
                path.unlink()

    def post(self, image, **fields):
        return self.client.post("/api/upload/", {"image": upload(image), **fields})

    def test_invalid_images(self):
        for file in (
            SimpleUploadedFile("bad.png", b"not an image"),
            SimpleUploadedFile("bad.jpg", upload(sample()).read()),
            upload(sample(size=(12001, 2))),
        ):
            self.assertEqual(
                self.client.post("/api/upload/", {"image": file}).status_code, 400
            )
        with override_settings(MAX_IMAGE_BYTES=5):
            self.assertEqual(self.post(sample()).status_code, 400)

    def test_reject_bad_regions(self):
        for regions in (
            "[]",
            "[[0,0,0,8]]",
            "[[0,0,300,1]]",
            "[[1,0,2,NaN]]",
            "[[true,1,3,5]]",
            "[[-1,1,9,9]]",
            "bad",
            "[[1,2,3]]",
        ):
            self.assertEqual(
                self.post(sample(), mode="manual", regions=regions).status_code, 400
            )
        self.assertFalse(list(settings.OUTPUT_DIR.iterdir()))

    def test_upload_guards(self):
        from .views import _processing

        self.assertEqual(
            self.client.post(
                "/api/upload/", HTTP_ORIGIN="https://example.org"
            ).status_code,
            403,
        )
        with _processing:
            self.assertEqual(self.post(sample()).status_code, 429)

    def test_exif_orientation(self):
        buf = io.BytesIO()
        image = sample(size=(120, 60))
        exif = image.getexif()
        exif[274] = 6
        image.save(buf, "JPEG", exif=exif)
        data = self.client.post(
            "/api/upload/",
            {
                "image": SimpleUploadedFile(
                    "rotated.jpg", buf.getvalue(), "image/jpeg"
                ),
                "mode": "manual",
                "regions": "[[1,90,30,110]]",
                "detect_only": "true",
            },
        ).json()
        self.assertEqual((data["width"], data["height"]), (60, 120))

    @override_settings(INPAINT_ENGINE="lama", MASK_DILATION=3)
    def test_real_lama(self):
        if not settings.LAMA_PATH.exists():
            self.skipTest("Big-LaMa checkpoint not installed")
        regions = [[100, 40, 170, 66]]
        image = sample(regions, size=(253, 127))
        data = self.post(image, mode="manual", regions=json.dumps(regions)).json()
        self.assertEqual(data["engine"], "lama")
        mask = build_mask((127, 253), [], regions, 3)
        with Image.open(settings.OUTPUT_DIR / Path(data["cleaned"]).name) as output:
            self.assertEqual(output.size, image.size)
            np.testing.assert_array_equal(
                np.asarray(image)[mask == 0], np.asarray(output)[mask == 0]
            )

    def test_mask_alignment_and_dilation(self):
        mask = build_mask((20, 30), [], [[0, 0, 3, 2], [29, 19, 30, 20]], 0)
        self.assertEqual(np.count_nonzero(mask), 7)
        self.assertEqual(mask[19, 29], 255)
        self.assertEqual(mask[0, 3], 0)
        self.assertEqual(build_mask((20, 30), [], [[0, 0, 3, 2]], 1)[0, 3], 255)

    def test_invalid_detections_are_discarded(self):
        rows = [
            [0.2, 0.3, 4.9, 9, 0.8, 0],
            [0, 0, 5, 5, 0.9, 1],
            [0, 0, 4, 5, 0.01, 0],
            [0, 1, 12, 9, 0.6, 0],
            [0, 0, 1, 2, float("nan"), 0],
            [6, 2, 1, 1, 0.8, 0],
        ]
        found = valid_detections(rows, 10, 10, 0.3)
        self.assertEqual([d["box"] for d in found], [[0, 0, 5, 9]])

    def test_manual_multiple_and_alpha(self):
        boxes = [[10, 12, 14, 15], [120, 30, 152, 48]]
        image = sample(boxes, alpha=True)
        response = self.post(image, mode="manual", regions=json.dumps(boxes))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "reconstruction_completed")
        self.assertEqual(data["watermarks_found"], 0)
        mask = build_mask((128, 256), [], boxes, 0)
        with Image.open(settings.OUTPUT_DIR / Path(data["cleaned"]).name) as output:
            self.assertEqual(output.size, image.size)
            before, after = np.asarray(image), np.asarray(output)
            np.testing.assert_array_equal(before[:, :, 3], after[:, :, 3])
            np.testing.assert_array_equal(before[mask == 0], after[mask == 0])
            for x, y, _, _ in boxes:
                self.assertFalse(np.array_equal(before[y, x], after[y, x]))

    @override_settings(INPAINT_ENGINE="ns")
    def test_high_resolution_and_fractional_selection(self):
        image = sample([[30, 40, 80, 58]], size=(3840, 2160))
        data = self.post(image, mode="manual", regions="[[30.8,40,79.4,58]]").json()
        self.assertEqual(data["regions"], [[30, 40, 80, 58]])
        self.assertEqual(data["engine"], "ns")
        with Image.open(settings.OUTPUT_DIR / Path(data["cleaned"]).name) as saved:
            self.assertEqual(saved.size, image.size)

    def test_missing_or_invalid_checkpoint(self):
        with override_settings(YOLO_MODEL_LOCAL_DIR=settings.UPLOAD_DIR):
            for _ in range(2):
                response = self.post(sample())
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["status"], "model_unavailable")
                self.assertNotIn(str(settings.BASE_DIR), response.json()["error"])
                (settings.UPLOAD_DIR / "best.pt").write_bytes(b"corrupt")
            (settings.UPLOAD_DIR / "best.pt").unlink()
            data = self.post(
                sample([[1, 2, 8, 9]]), mode="combined", regions="[[1,2,8,9]]"
            ).json()
            self.assertIn("model_unavailable", data["states"])
            self.assertTrue(data["warnings"])

    @override_settings(INPAINT_ENGINE="lama")
    def test_lama_failure(self):
        with override_settings(LAMA_PATH=settings.MEDIA_ROOT / "missing.pt"):
            data = self.post(
                sample([[20, 10, 55, 40]]), mode="manual", regions="[[20,10,55,40]]"
            ).json()
            self.assertEqual(data["engine"], "telea")
            self.assertTrue(data["warnings"])

    def test_manual_review_does_not_publish_results(self):
        data = self.post(
            sample(), mode="manual", detect_only="true", regions="[[10,2,30,4]]"
        ).json()
        self.assertNotIn("cleaned", data)
        self.assertFalse(list(settings.OUTPUT_DIR.iterdir()))

    def test_real_detector_blank_image(self):
        if not (settings.YOLO_MODEL_LOCAL_DIR / settings.YOLO_MODEL_FILENAME).exists():
            self.skipTest("Custom YOLO11x checkpoint not installed")
        self.assertIs(get_model(), get_model())
        response = self.post(Image.new("RGB", (512, 512), "white"))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"], NO_DETECTION)
        self.assertEqual(response.json()["status"], "manual_selection_required")
        self.assertNotIn("cleaned", response.json())
