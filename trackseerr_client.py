#!/usr/bin/env python3
"""
Trackseerr client for ultimate-music-manager.
Provides the same interface as the Lidarr client but for Trackseerr API.
"""
import requests
import logging
from typing import Dict, List, Optional, Any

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

    def _headers(self) -> Dict[str, str]:
        """Get headers for Trackseerr API requests"""
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        if self.feed_token:
            headers['X-Api-Key'] = self.feed_token
        return headers

    def _get(self, path: str, params: dict = None):
        """Make GET request to Trackseerr API"""
        url = f"{self.url}{path}"
        response = requests.get(url, headers=self.headers, params=params, timeout=10)
        response.raise_for_status()
        return response.json()

    def _post(self, path: str, json_data: dict = None):
        """Make POST request to Trackseerr API"""
        url = f"{self.url}{path}"
        response = requests.post(url, headers=self.headers, json=json_data, timeout=10)
        response.raise_for_status()
        return response.json()

    def _post_sync(self, path: str, payload: dict = None):
        """Make POST request to Trackseerr sync webhook"""
        url = f"{self.url}{path}"
        response = requests.post(url, headers=self.headers, json=payload, timeout=10)
        response.raise_for_status()
        return response.json()

    # Search endpoints
    def search_artists(self, q: str):
        """Search for artists by query"""
        return self._get("/api/search/artist", params={"q": q})

    def search_albums(self, q: str):
        """Search for albums by query"""
        return self._get("/api/search/album", params={"q": q})

    def search_tracks(self, q: str):
        """Search for tracks by query"""
        return self._get("/api/search/track", params={"q": q})

    def search_all(self, q: str):
        """Search all (artists, albums, tracks)"""
        return self._get("/api/search", params={"q": q})

    # Library endpoints
    def get_artist(self, artist_id: int):
        """Get artist by ID"""
        return self._get(f"/api/library/artist/{artist_id}")

    def get_album(self, album_id: int):
        """Get album by ID"""
        return self._get(f"/api/library/album/{album_id}")

    def get_track(self, track_id: int):
        """Get track by ID"""
        return self._get(f"/api/library/track/{track_id}")

    def get_artist_by_foreign_id(self, foreign_artist_id: str):
        """Get artist by foreign artist ID (MusicBrainz ID)"""
        return self._get(f"/api/library/artist/foreign/{foreign_artist_id}")

    def get_album_by_foreign_id(self, foreign_album_id: str):
        """Get album by foreign album ID"""
        return self._get(f"/api/library/album/foreign/{foreign_album_id}")

    def get_track_by_foreign_id(self, foreign_track_id: str):
        """Get track by foreign track ID"""
        return self._get(f"/api/library/track/foreign/{foreign_track_id}")

    # Request endpoints
    def create_request(self, request_type: str, ids: List[int], user_id: int):
        """
        Create a new request

        Args:
            request_type: 'track' | 'album' | 'discography'
            ids: List of track/album/artist IDs
            user_id: User ID making the request

        Returns:
            Dict with request info
        """
        payload = {
            "type": request_type,
            "ids": ids,
            "userId": user_id
        }
        return self._post("/api/requests", payload)

    def get_requests(self, state: str = None):
        """Get requests, optionally filtered by state"""
        params = {"state": state} if state else None
        return self._get("/api/requests", params=params)

    def get_request(self, request_id: int):
        """Get request by ID"""
        return self._get(f"/api/requests/{request_id}")

    def approve_request(self, request_id: int):
        """Approve a request"""
        return self._post(f"/api/requests/{request_id}/approve")

    def deny_request(self, request_id: int):
        """Deny a request"""
        return self._post(f"/api/requests/{request_id}/deny")

    # Library endpoints
    def get_library_artists(self):
        """Get all artists in library"""
        return self._get("/api/library/artists")

    def get_library_albums(self):
        """Get all albums in library"""
        return self._get("/api/library/albums")

    def get_library_tracks(self):
        """Get all tracks in library"""
        return self._get("/api/library/tracks")

    def get_album_tracks(self, album_id: int):
        """Get tracks for an album"""
        return self._get(f"/api/library/album/{album_id}/tracks")

    def get_artist_albums(self, artist_id: int):
        """Get albums by artist"""
        return self._get(f"/api/library/artist/{artist_id}/albums")

    # Playlist endpoints
    def import_playlist(self, source: str, identifier: str, user_id: int):
        """
        Import a playlist from external source

        Args:
            source: 'spotify' | 'deezer' | 'youtubeMusic' | 'lastfm' | 'listenbrainz' | 'csv' | 'rss' | 'text'
            identifier: Playlist URL/ID/identifier
            user_id: User ID requesting the import
        """
        payload = {
            "source": source,
            "identifier": identifier,
            "userId": user_id
        }
        return self._post("/api/playlists/import", payload)

    def get_missing_tracks(self, fmt: str = "json"):
        """Get missing tracks in various formats (json, csv, rss, text)"""
        return self._get(f"/api/missing/{fmt}")

    # Sync webhook (for Lidarr mode)
    def sync_webhook(self, payload: Dict):
        """Handle Lidarr webhook sync"""
        return self._post("/api/sync/webhook", payload)

    # Quality profiles
    def get_quality_profiles(self):
        return self._get("/api/quality-profiles")

    def get_quality_profile(self, profile_id: int):
        return self._get(f"/api/quality-profiles/{profile_id}")

    # Root folders
    def get_root_folders(self):
        return self._get("/api/root-folders")

    # Sync webhook endpoint for Lidarr mode
    def sync_webhook(self, payload: Dict):
        """Handle Lidarr webhook sync (download/upgrade events)"""
        return self._post("/api/sync/webhook", payload)


def create_trackseerr_client(url: str = None, feed_token: str = None):
    """Factory function to create TrackseerrClient from environment"""
    import os
    url = url or os.environ.get("TRACKSEERR_URL", "http://trackseerr:5250")
    feed_token = feed_token or os.environ.get("FEED_TOKEN", "")
    return TrackseerrClient(url, feed_token)


def create_lidarr_client(url: str = None, api_key: str = None):
    """Factory function to create LidarrClient from environment"""
    import os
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
    import os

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
            use_trackseerr = trackseerr_ok and not lidarr_ok
            if not trackseerr_ok and not lidarr_ok:
                # Neither is reachable: keep the previous default rather than
                # hanging the caller on a second failed probe.
                use_trackseerr = False

    return create_trackseerr_client() if use_trackseerr else lidarr


def create_request_client(use_trackseerr: bool = None):
    """Factory function to create the appropriate library client.

    Defaults to the dynamic library-manager selection (see
    create_library_client); UMM_REQUEST_BACKEND=trackseerr|lidarr forces a side.
    """
    return create_library_client(use_trackseerr)