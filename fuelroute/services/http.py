"""One pooled HTTP session, so repeat calls skip the TCP and TLS handshakes."""

import requests
from django.conf import settings

session = requests.Session()
session.headers["User-Agent"] = settings.HTTP_USER_AGENT
