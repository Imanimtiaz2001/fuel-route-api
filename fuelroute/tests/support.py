import json
from pathlib import Path
from unittest import mock

import requests

FIXTURES = Path(__file__).parent / "fixtures"


def recorded(name):
    """A response recorded from the live OSRM server."""
    return json.loads((FIXTURES / f"{name}.json").read_text())


def reply(body, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
    return response


def fake_http(*replies):
    """Replace all outgoing HTTP. Each item is a response or an exception to raise."""
    return mock.patch("fuelroute.services.http.session.get", side_effect=list(replies))


def encode_polyline(points):
    out, previous = [], (0, 0)
    for lat, lng in points:
        current = round(lat * 1e5), round(lng * 1e5)
        for value in (current[0] - previous[0], current[1] - previous[1]):
            value = ~(value << 1) if value < 0 else value << 1
            while value >= 0x20:
                out.append(chr((0x20 | (value & 0x1F)) + 63))
                value >>= 5
            out.append(chr(value + 63))
        previous = current
    return "".join(out)
