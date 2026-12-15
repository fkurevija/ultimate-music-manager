"""Tests for the Trackseerr backend support: trackseerr_client factories and
the unmonitor_non_studio request layer (_request / _set_monitored / _fetch_albums).

Regression coverage for PR #15 review findings: mutations must return status
codes (not response bodies), and HTTP errors must not crash the batch.
"""
import contextlib
import json
import os
import sys
import unittest
import unittest.mock as m
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import trackseerr_client as tc
import unmonitor_non_studio as u


def _mock_response(body=b"", status=200):
    resp = m.MagicMock()
    resp.__enter__.return_value = resp
    resp.read.return_value = body
    resp.status = status
    return resp


class TestRequest(unittest.TestCase):
    """GETs return parsed bodies; mutations return status codes; HTTP errors
    never crash a mutation (the old lid_put contract)."""

    def setUp(self):
        self.client = u.LidarrClient("http://lidarr.test", "key")

    def test_put_with_json_body_returns_status_not_body(self):
        # Lidarr answers PUT /album/{id} with the album object; returning the
        # dict made main() misreport a successful unmonitor as an error.
        body = json.dumps({"id": 7, "monitored": False}).encode()
        with m.patch.object(urllib.request, "urlopen", return_value=_mock_response(body, 200)):
            result = u._request(self.client, "PUT", "/api/v1/album/7", {"monitored": False})
        self.assertEqual(result, 200)

    def test_put_http_error_returns_code_instead_of_raising(self):
        # An unhandled HTTPError crashed the whole batch on one failed album;
        # lid_put caught it and returned e.code.
        err = urllib.error.HTTPError("http://lidarr.test/api/v1/album/7", 500, "Server Error", {}, None)
        with m.patch.object(urllib.request, "urlopen", side_effect=err):
            result = u._request(self.client, "PUT", "/api/v1/album/7", {"monitored": False})
        self.assertEqual(result, 500)

    def test_get_returns_parsed_body(self):
        body = json.dumps([{"id": 1, "title": "X"}]).encode()
        with m.patch.object(urllib.request, "urlopen", return_value=_mock_response(body, 200)):
            result = u._request(self.client, "GET", "/api/v1/album")
        self.assertEqual(result, [{"id": 1, "title": "X"}])

    def test_get_http_error_propagates(self):
        # Fail fast on the initial library fetch (matches old lid_get behavior).
        err = urllib.error.HTTPError("http://lidarr.test/api/v1/album", 500, "Server Error", {}, None)
        with m.patch.object(urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(urllib.error.HTTPError):
                u._request(self.client, "GET", "/api/v1/album")

    def test_lidarr_api_key_sent_as_header_not_query(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["headers"] = dict(req.headers)
            return _mock_response(b"", 200)

        with m.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            u._request(self.client, "PUT", "/api/v1/album/7", {"monitored": False})
        # urllib capitalizes header keys; the key must not leak into the URL.
        self.assertEqual(seen["headers"].get("X-api-key"), "key")
        self.assertNotIn("apikey", seen["url"])


class TestSetMonitored(unittest.TestCase):
    def test_lidarr_sends_full_album_payload(self):
        client = u.LidarrClient("http://lidarr.test", "key")
        album = {"id": 7, "title": "X", "monitored": True}
        with m.patch.object(u, "_request", return_value=200) as req:
            status = u._set_monitored(client, album, False)
        self.assertEqual(status, 200)
        client_arg, method, path, payload = req.call_args[0]
        self.assertIs(client_arg, client)
        self.assertEqual(method, "PUT")
        self.assertEqual(path, "/api/v1/album/7")
        self.assertFalse(payload["monitored"])
        self.assertEqual(payload["title"], "X")  # full object preserved

    def test_trackseerr_hits_monitored_endpoint(self):
        client = tc.TrackseerrClient("http://ts.test", "tok")
        with m.patch.object(u, "_request", return_value=204) as req:
            status = u._set_monitored(client, {"id": 42, "monitored": True}, False)
        self.assertEqual(status, 204)
        _, method, path, payload = req.call_args[0]
        self.assertEqual(method, "PUT")
        self.assertEqual(path, "/api/library/albums/42/monitored")
        self.assertEqual(payload, {"monitored": False})

    def test_lidarr_put_targets_url_exactly_once(self):
        # Regression: _album_monitored_url returned an absolute URL and
        # _request prepended client.url again -> doubled, unusable URL.
        client = u.LidarrClient("http://lidarr.test", "key")
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            return _mock_response(b"", 200)

        with m.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            status = u._set_monitored(client, {"id": 7, "monitored": True}, False)
        self.assertEqual(status, 200)
        self.assertEqual(seen["url"], "http://lidarr.test/api/v1/album/7")

    def test_trackseerr_put_targets_url_exactly_once(self):
        client = tc.TrackseerrClient("http://ts.test", "tok")
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            return _mock_response(b"", 200)

        with m.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            status = u._set_monitored(client, {"id": 42, "monitored": True}, False)
        self.assertEqual(status, 200)
        self.assertEqual(seen["url"], "http://ts.test/api/library/albums/42/monitored")


class TestFetchAlbums(unittest.TestCase):
    def test_trackseerr_pagination(self):
        client = tc.TrackseerrClient("http://ts.test", "tok")
        # ids start at 1: _fetch_albums filters entries with a falsy id
        page1 = [{"id": i, "foreign_album_id": f"mb{i}", "monitored": True} for i in range(1, 101)]
        page2 = [{"id": 101, "foreign_album_id": "mb101", "monitored": False}]
        with m.patch.object(u, "_request", side_effect=[page1, page2]) as req:
            albums = u._fetch_albums(client)
        self.assertEqual(req.call_count, 2)
        self.assertEqual(len(albums), 101)
        self.assertEqual(albums[100]["foreignAlbumId"], "mb101")
        self.assertFalse(albums[100]["monitored"])

    def test_trackseerr_dict_wrapped_page(self):
        client = tc.TrackseerrClient("http://ts.test", "tok")
        page = {"albums": [{"id": 5, "foreign_album_id": "mb5", "monitored": True}]}
        with m.patch.object(u, "_request", return_value=page):
            albums = u._fetch_albums(client)
        self.assertEqual(albums, [{"id": 5, "foreignAlbumId": "mb5", "monitored": True}])

    def test_lidarr_records_wrapper(self):
        client = u.LidarrClient("http://lidarr.test", "key")
        data = {"records": [{"id": 1, "foreignAlbumId": "a"}, {"id": 2, "foreignAlbumId": "b"}]}
        with m.patch.object(u, "_request", return_value=data):
            albums = u._fetch_albums(client)
        self.assertEqual([a["id"] for a in albums], [1, 2])


class TestCreateLibraryClient(unittest.TestCase):
    def _backends(self, lidarr_ok, ts_ok):
        lidarr = m.MagicMock(name="lidarr")
        lidarr.test_connection.return_value = {"success": lidarr_ok}
        ts = m.MagicMock(name="trackseerr")
        ts.test_connection.return_value = {"success": ts_ok}
        return lidarr, ts

    def _run(self, lidarr_ok, ts_ok, backend=None, mode=None):
        lidarr, ts = self._backends(lidarr_ok, ts_ok)
        with contextlib.ExitStack() as stack:
            stack.enter_context(m.patch.dict("os.environ"))
            stack.enter_context(m.patch.object(tc, "create_lidarr_client", return_value=lidarr))
            stack.enter_context(m.patch.object(tc, "create_trackseerr_client", return_value=ts))
            if mode is not None:
                stack.enter_context(m.patch.object(tc, "_trackseerr_library_mode", return_value=mode))
            os.environ.pop("UMM_REQUEST_BACKEND", None)
            if backend is not None:
                os.environ["UMM_REQUEST_BACKEND"] = backend
            client = tc.create_library_client()
        return client, lidarr, ts

    def test_override_trackseerr(self):
        client, _, ts = self._run(False, False, backend="trackseerr")
        self.assertIs(client, ts)

    def test_override_lidarr(self):
        client, lidarr, _ = self._run(False, False, backend="lidarr")
        self.assertIs(client, lidarr)

    def test_only_trackseerr_reachable(self):
        client, _, ts = self._run(False, True)
        self.assertIs(client, ts)

    def test_only_lidarr_reachable(self):
        client, lidarr, _ = self._run(True, False)
        self.assertIs(client, lidarr)

    def test_neither_reachable_falls_back_to_lidarr(self):
        client, lidarr, _ = self._run(False, False)
        self.assertIs(client, lidarr)

    def test_both_reachable_follows_trackseerr_lidarr_mode(self):
        client, lidarr, _ = self._run(True, True, mode="lidarr")
        self.assertIs(client, lidarr)

    def test_both_reachable_defaults_to_trackseerr_when_mode_unreadable(self):
        client, _, ts = self._run(True, True, mode="")
        self.assertIs(client, ts)


class TestTrackseerrClientConnection(unittest.TestCase):
    def test_connection_success(self):
        client = tc.TrackseerrClient("http://ts.test", "tok")
        resp = m.MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"version": "1.2.3"}
        with m.patch.object(tc.requests, "get", return_value=resp):
            result = client.test_connection()
        self.assertTrue(result["success"])
        self.assertEqual(result["version"], "1.2.3")

    def test_connection_invalid_feed_token(self):
        client = tc.TrackseerrClient("http://ts.test", "bad")
        resp = m.MagicMock()
        resp.status_code = 401
        with m.patch.object(tc.requests, "get", return_value=resp):
            result = client.test_connection()
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "Invalid feed token")

    def test_feed_token_sent_as_header(self):
        client = tc.TrackseerrClient("http://ts.test", "tok")
        self.assertEqual(client.headers.get("X-Api-Key"), "tok")


if __name__ == "__main__":
    unittest.main()