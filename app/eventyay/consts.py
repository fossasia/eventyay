import zoneinfo
from enum import StrEnum
from pathlib import Path


# The root directory of the project, where "./manage.py" file is located.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

TIMEZONE_CHOICES = sorted(
    [tz for tz in zoneinfo.available_timezones() if not tz.startswith('Etc/') and tz != 'localtime']
)

# The directory for frontend development resources (node_modules, build scripts, etc.).
FRONTEND_DEV_DIR = PROJECT_ROOT / 'eventyay' / 'webapp'

# Default plugins enabled for new events
DEFAULT_PLUGINS = (
    'eventyay.plugins.checkinlists',
)

# Published at https://www.cloudflare.com/ips/
CLOUDFLARE_NETWORKS = (
    '173.245.48.0/20',
    '103.21.244.0/22',
    '103.22.200.0/22',
    '103.31.4.0/22',
    '141.101.64.0/18',
    '108.162.192.0/18',
    '190.93.240.0/20',
    '188.114.96.0/20',
    '197.234.240.0/22',
    '198.41.128.0/17',
    '162.158.0.0/15',
    '104.16.0.0/13',
    '104.24.0.0/14',
    '172.64.0.0/13',
    '131.0.72.0/22',
    '2400:cb00::/32',
    '2606:4700::/32',
    '2803:f800::/32',
    '2405:b500::/32',
    '2405:8100::/32',
    '2a06:98c0::/29',
    '2c0f:f248::/32',
)

# Email configuration constants
EVENTYAY_EMAIL_NONE_VALUE = 'info@eventyay.com'

# Zoom levels for the event geolocation map (Leaflet / OpenStreetMap tiles).
# Keep GEO_ZOOM_DEFAULT in sync with DEFAULT_ZOOM in pretixcontrol/js/ui/geo.js
# and pretixpresale/js/ui/public_geo.js.
GEO_ZOOM_MIN = 0
GEO_ZOOM_MAX = 18
GEO_ZOOM_DEFAULT = 15

class SizeKey(StrEnum):
    UPLOAD_SIZE_CSV = "upload_size_csv"
    UPLOAD_SIZE_IMAGE = "upload_size_image"
    UPLOAD_SIZE_PDF = "upload_size_pdf"
    UPLOAD_SIZE_XLSX = "upload_size_xlsx"
    UPLOAD_SIZE_ATTACHMENT = "upload_size_attachment"
    UPLOAD_SIZE_MAIL = "upload_size_mail"
    UPLOAD_SIZE_QUESTION = "upload_size_question"
    UPLOAD_SIZE_OTHER = "upload_size_other"

    RESPONSE_SIZE_WEBHOOK = "response_size_webhook"
