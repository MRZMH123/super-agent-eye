import io
import json
import os
import unittest
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from backend import credentials, navigation
from backend.deepseek import ProviderError


class NavigationTest(unittest.TestCase):
    def test_amap_server_credentials(self):
        value = "unit-test-only"
        with patch.dict(os.environ, {"AMAP_WEB_SERVICE_KEY": "  " + value + " "}), patch.object(credentials, "_read_blob") as read:
            self.assertEqual(credentials.load_amap_key(), value)
            read.assert_not_called()
        for blob, expected in [(value.encode(), value), (value.encode("utf-16-le"), value), (b"", ""), (b"\xff", "")]:
            with self.subTest(blob=blob), patch.dict(os.environ, {"AMAP_WEB_SERVICE_KEY": ""}), \
                    patch.object(credentials, "_read_blob", return_value=blob) as read:
                self.assertEqual(credentials.load_amap_key(), expected)
                read.assert_called_once_with("SuperAgentEye/AMap")
        with patch.object(credentials.os, "name", "nt"), patch.object(credentials, "_write_key") as write:
            credentials.save_amap_key(value)
            write.assert_called_once_with(value, "SuperAgentEye/AMap", "AMap")
            with self.assertRaises(ValueError):
                credentials.save_amap_key("x")
            self.assertEqual(write.call_count, 1)

    def test_missing_key_does_not_send_location(self):
        with patch.object(navigation, "build_opener") as opener, self.assertRaises(ProviderError) as caught:
            navigation.convert_location("", navigation.Location(lng=120, lat=30))
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(str(caught.exception), navigation.UNAVAILABLE)
        opener.assert_not_called()

    def test_text_search_keeps_city_and_query_as_parameters(self):
        response = {"status": "1", "pois": [
            {"id": "poi-id", "name": "西站", "cityname": "杭州市", "address": [], "location": "119.98,30.3"},
            {"id": "invalid", "name": "无坐标", "location": "nan,30"},
        ]}
        with patch.object(navigation, "build_opener") as opener:
            upstream = opener.return_value.open
            upstream.return_value = io.BytesIO(json.dumps(response).encode())
            query = "西站 & A"
            result = navigation.search_places("test-key", navigation.PlaceSearch(query=query, city="杭州"))
            url = urlsplit(upstream.call_args.args[0])
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "restapi.amap.com", "/v5/place/text"))
            params = parse_qs(url.query)
            self.assertEqual((params["keywords"], params["region"], params["key"]), ([query], ["杭州"], ["test-key"]))
            self.assertNotIn("location", params)
        self.assertEqual(result["places"], [{"id": "poi-id", "name": "西站", "address": "杭州市",
            "location": {"lng": 119.98, "lat": 30.3}, "distanceMeters": None}])

    def test_upstream_errors_are_sanitized(self):
        for body, status in [
            ({"status": "0", "infocode": "10009", "info": "private-message"}, 403),
            ({"status": "0", "infocode": "10003", "info": "private-message"}, 429),
            ({"status": "0", "infocode": "20803", "info": "private-message"}, 422),
            ([], 502),
        ]:
            with self.subTest(status=status), patch.object(navigation, "build_opener") as opener:
                opener.return_value.open.return_value = io.BytesIO(json.dumps(body).encode())
                with self.assertRaises(ProviderError) as caught:
                    navigation.convert_location("private-key", navigation.Location(lng=120, lat=30))
                self.assertEqual(caught.exception.status, status)
                self.assertNotIn("private", str(caught.exception))
                if status in {403, 429}:
                    self.assertEqual(str(caught.exception), navigation.UNAVAILABLE)
        with patch.object(navigation, "build_opener") as opener:
            opener.return_value.open.side_effect = URLError("private-key")
            with self.assertRaises(ProviderError) as caught:
                navigation.convert_location("private-key", navigation.Location(lng=120, lat=30))
            self.assertEqual(caught.exception.status, 503)
            self.assertNotIn("private", str(caught.exception))

    def test_no_route_and_malformed_steps(self):
        trip = navigation.WalkingRoute(origin={"lng": 120, "lat": 30}, destination={"lng": 120, "lat": 30.2})
        for reply, status in [
            ({"count": "0", "route": {"paths": []}}, 404),
            ({"route": {"paths": [{}]}}, 502),
            ({"route": {"paths": [{"distance": "3", "cost": {"duration": "2"}, "steps": [{}]}]}}, 502),
        ]:
            with self.subTest(reply=reply), patch.object(navigation, "request_amap", return_value=reply):
                with self.assertRaises(ProviderError) as caught:
                    navigation.plan_walk("test-key", trip)
                self.assertEqual(caught.exception.status, status)
