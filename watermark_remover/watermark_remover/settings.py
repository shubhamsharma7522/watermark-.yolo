"""Minimal Django settings — no database, no admin."""
import os
from pathlib import Path
from secrets import token_urlsafe

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or token_urlsafe(48)
DEBUG = os.getenv("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
SECURE_SSL_REDIRECT = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = 0 if DEBUG else int(os.getenv("DJANGO_HSTS_SECONDS", "0"))

INSTALLED_APPS = [
    'django.contrib.staticfiles',
    'remover',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'watermark_remover.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.template.context_processors.static',
                'django.template.context_processors.media',
            ],
        },
    },
]

# No database
DATABASES: dict[str, dict] = {}

# Static
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / "staticfiles"

# Media
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
UPLOAD_DIR = MEDIA_ROOT / 'uploads'
OUTPUT_DIR = MEDIA_ROOT / 'outputs'

for d in [UPLOAD_DIR, OUTPUT_DIR]:
    os.makedirs(d, exist_ok=True)

# File upload
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 24_000_000
FILE_UPLOAD_MAX_MEMORY_SIZE = MAX_IMAGE_BYTES
DATA_UPLOAD_MAX_NUMBER_FILES = 1
MEDIA_TTL_SECONDS = 86400

# YOLO model
YOLO_MODEL_REPO = 'corzent/yolo11x_watermark_detection'
YOLO_MODEL_FILENAME = 'best.pt'
YOLO_MODEL_LOCAL_DIR = BASE_DIR / 'models'
# corzent/yolo11x_watermark_detection @ 796a3b58a1121f20c5976d59314baea3db659a66
YOLO_SHA256 = "6ac71b6ab8db27ec7928b5176e60a359c65e1579a5c1d58cf2f98df30cf3085e"
YOLO_CONF = float(os.getenv("YOLO_CONF", "0.30"))
YOLO_IOU = float(os.getenv("YOLO_IOU", "0.45"))
YOLO_IMGSZ = int(os.getenv("YOLO_IMGSZ", "960"))
MASK_DILATION = int(os.getenv("MASK_DILATION", "3"))
INPAINT_ENGINE = os.getenv("INPAINT_ENGINE", "auto")  # auto, lama, telea, ns
LAMA_PATH = YOLO_MODEL_LOCAL_DIR / "big-lama.pt"
# https://github.com/Sanster/models/releases/download/add_big_lama/big-lama.pt
LAMA_SHA256 = "344c77bbcb158f17dd143070d1e789f38a66c04202311ae3a258ef66667a9ea9"

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
