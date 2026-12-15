#!/usr/bin/env python3
"""
Trackseerr client for ultimate-music-manager.

Minimal client surface for the library-manager selector: enough for
unmonitor_non_studio.py to pick and probe the active backend. The full
Trackseerr API surface (search/library/requests/playlists) belongs in a
follow-up change with its own tests.
"""
import logging
import os
from typing import Dict, Optional

import requests

logger = logging.getLogger(__name__)


class TrackseerrClient:
    """Client for interacting with Trackseerr API"""

    def __init__(self, url: str, feed_token: str = ""):
        """
        Initialize Trackseerr client

        Args:
            url: Trackseerr base URL (e.g., http://trackseerr:5250)
            feed_token: Trackseerr feed token (optional, for webhook/feeds)
        """
        self.url = url.rstrip('/')
        self.feed_token = feed_token
        self.headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        if feed_token:
            self.headers['X-Api-Key'] = feed_token

    def test_connection(self) -> Dict:
        """
        Test connection to Trackseerr

        Returns:
            Dict with success status and message
        """
        try:
            response = requests.get(
                f"{self.url}/api/system/status",
                headers=self.headers,
                timeout=10
            )

            if response.status_code == 200:
                data = response.json()
                return {
                    'success': True,
                    'message': f"Connected to Trackseerr v{data.get('version', 'unknown')}",
                    'version': data.get('version')
                }
            elif response.status_code == 401:
                return {
                    'success': False,
                    'error': 'Invalid feed token'
                }
            else:
                return {
                    'success': False,
                    'error': f'Connection failed with status code: {response.status_code}'
                }
        except requests.exceptions.ConnectionError:
            return {
                'success': False,
                'error': 'Could not connect to Trackseerr. Please check the URL.'
            }
        except Exception as e:
            logger.error(f"Error testing Trackseerr connection: {e}")
            return {
                'success': False,
                'error': str(e)
            }

    def _get(self, path: str, params: dict = None):
        """Make GET request to Trackseerr API"""
        url = f"{self.url}{path}"
        response = requests.get(url, headers=self.headers, params=params, timeout=10)
        response.raise_for_status()
        return response.json()


def create_trackseerr_client(url: Optional[str] = None, feed_token: Optional[str] = None):
    """Factory function to create TrackseerrClient from environment"""
    url = url or os.environ.get("TRACKSEERR_URL", "http://trackseerr:5250")
    feed_token = feed_token or os.environ.get("FEED_TOKEN", "")
    return TrackseerrClient(url, feed_token)


def create_lidarr_client(url: Optional[str] = None, api_key: Optional[str] = None):
    """Factory function to create LidarrClient from environment"""
    from unmonitor_non_studio import LidarrClient
    if url is None:
        url = os.environ.get("LIDARR_URL") or os.environ.get("LIDARR_API_URL", "http://localhost:8686")
        if url.endswith("/api/v1"):
            url = url[:-len("/api/v1")]
    if api_key is None:
        api_key = os.environ.get("LIDARR_API_KEY", "")
    return LidarrClient(url, api_key)


def _trackseerr_library_mode(client) -> str:
    """Read Trackseerr's library-manager mode (native|lidarr), or '' if unreadable."""
    try:
        data = client._get("/api/settings/media-management")
        settings = data.get("settings", data) if isinstance(data, dict) else {}
        return str(settings.get("library_mode") or "").lower()
    except Exception:
        return ""


def create_library_client(use_trackseerr: Optional[bool] = None):
    """Pick the active library manager.

    If one backend is configured and reachable, use it. If both are reachable,
    follow Trackseerr's own library-manager switch (native -> Trackseerr,
    lidarr -> Lidarr). An explicit ``use_trackseerr`` or UMM_REQUEST_BACKEND
    overrides the automatic choice.
    """
    lidarr = create_lidarr_client()
    trackseerr = create_trackseerr_client()
    lidarr_ok = bool(lidarr.test_connection().get("success"))
    trackseerr_ok = bool(trackseerr.test_connection().get("success"))

    if use_trackseerr is None:
        override = os.environ.get("UMM_REQUEST_BACKEND")
        if override:
            use_trackseerr = override.lower() == "trackseerr"
        elif lidarr_ok and trackseerr_ok:
            mode = _trackseerr_library_mode(trackseerr)
            # Unknown/unreadable mode defaults to native (Trackseerr).
            use_trackseerr = mode in ("", "native", "trackseerr")
        else:
            # One or zero reachable: Trackseerr only when it is the one that
            # answered; otherwise fall back to Lidarr.
            use_trackseerr = trackseerr_ok and not lidarr_ok

    return trackseerr if use_trackseerr else lidarr