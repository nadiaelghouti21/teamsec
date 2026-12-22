import os


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "development-only")
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
ROOT_URLCONF = "adapter.urls"
MIDDLEWARE = []
INSTALLED_APPS = []
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
