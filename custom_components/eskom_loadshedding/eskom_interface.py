"""HTTP interface to the EskomSePush API (v2.0 and v3.0 dual-path)."""

import logging
import socket

import aiohttp

from . import esp_normalizers
from .const import API_V3, BASE_API_URL, REQUEST_TIMEOUT_S, V3_BASE_API_URL
from .esp_normalizers import EskomAPIError, EskomAuthError

_LOGGER: logging.Logger = logging.getLogger(__package__)

_RATELIMIT_HEADERS = (
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-used",
    "x-ratelimit-reset",
)


class EskomInterface:
    """Interface class to obtain loadshedding information using the EskomSePush API"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        area_id: str = None,
        status_api_version: str = "v2",
        area_api_version: str = "v2",
        v3_area_id: str = None,
        schedule_id: str = None,
        v3_area_info: dict = None,
    ):
        """Initializes class parameters"""
        self.session = session
        self.api_key = api_key
        self.area_id = area_id
        self.base_url = BASE_API_URL
        self.status_api_version = status_api_version
        self.area_api_version = area_api_version
        self.v3_area_id = v3_area_id
        self.schedule_id = schedule_id
        self.v3_area_info = v3_area_info
        self.latest_ratelimit = None
        self.headers = {
            "Token": api_key,
        }

    async def async_query_api(
        self, endpoint: str, payload: dict = None, base_url: str = None
    ):
        """Queries a given endpoint on the EskomSePush API.

        Raises EskomAuthError on HTTP 401/403 and EskomAPIError on any other
        non-200 response, timeout, network failure, or undecodable body —
        so the coordinator marks entities unavailable instead of freezing
        them on garbage data. Successful calls also capture the
        x-ratelimit-* quota headers when present.
        """
        query_url = (base_url or self.base_url) + endpoint
        try:
            async with self.session.get(
                url=query_url,
                headers=self.headers,
                params=payload,
                timeout=REQUEST_TIMEOUT_S,
            ) as resp:
                if "x-ratelimit-limit" in resp.headers:
                    self.latest_ratelimit = {
                        key: resp.headers.get(key) for key in _RATELIMIT_HEADERS
                    }
                # Classify auth failures on status alone — the body may not
                # be JSON (spec documents 401, live API serves 403 today)
                if resp.status in (401, 403):
                    raise EskomAuthError(
                        f"{endpoint}: authentication rejected (HTTP {resp.status})",
                        status=resp.status,
                    )
                try:
                    data = await resp.json()
                except (aiohttp.ContentTypeError, ValueError) as exception:
                    raise EskomAPIError(
                        f"{endpoint}: undecodable response (HTTP {resp.status})",
                        status=resp.status,
                    ) from exception
                if resp.status != 200:
                    message = data.get("error") if isinstance(data, dict) else data
                    raise EskomAPIError(
                        f"{endpoint}: HTTP {resp.status}: {message}",
                        status=resp.status,
                    )
                return data
        except (TimeoutError, aiohttp.ClientError, socket.gaierror) as exception:
            _LOGGER.error(
                "Error fetching information from %s: %s", query_url, exception
            )
            raise EskomAPIError(
                f"{endpoint}: request failed: {exception}"
            ) from exception

    async def async_get_status(self) -> dict:
        """Fetches the current loadshedding status (v2)"""
        # Query the API
        return await self.async_query_api("/status")

    async def async_get_status_v3(self) -> dict:
        """Fetches the current loadshedding status (v3), normalized to v2 shape"""
        # Query the API
        data = await self.async_query_api("/status", base_url=V3_BASE_API_URL)
        return esp_normalizers.normalize_v3_status(data)

    async def async_get_allowance(self):
        """Fetches the current API allowance (v2, free)"""
        # Query the API
        return await self.async_query_api("/api_allowance")

    async def async_get_area_information(self):
        """Fetches local loadshedding event information (v2)"""
        # Query the API
        payload = {"id": self.area_id}
        return await self.async_query_api("/area", payload=payload)

    async def async_get_v3_area_info(self) -> dict:
        """Returns the static v2 'info' block for the configured v3 area.

        Prefers operator-configured values; falls back to a single /area
        fetch (1 credit), cached on the instance for its lifetime.
        """
        if self.v3_area_info and self.v3_area_info.get("name"):
            return self.v3_area_info
        if not self.v3_area_id:
            raise EskomAPIError(
                "/area: no v3_area_id configured and no area_name to use as cache"
            )
        data = await self.async_query_api(
            "/area", payload={"id": self.v3_area_id}, base_url=V3_BASE_API_URL
        )
        esp_normalizers.ensure_error_free(data, "/area")
        region = ", ".join(
            part
            for part in (data.get("municipality", ""), data.get("province", ""))
            if part
        )
        self.v3_area_info = {"name": data.get("name", ""), "region": region}
        return self.v3_area_info

    async def async_get_area_information_v3(self):
        """Fetches local loadshedding information (v3), normalized to v2 shape"""
        area_info = await self.async_get_v3_area_info()
        data = await self.async_query_api(
            "/schedule", payload={"id": self.schedule_id}, base_url=V3_BASE_API_URL
        )
        return esp_normalizers.v3_schedule_to_area_information(data, area_info)

    async def async_search_areas(self, area_search: str):
        """Searches for areas matching a search string (v2)"""
        # Query the API
        payload = {"text": area_search}
        return await self.async_query_api("/areas_search", payload=payload)

    async def async_get_data(self):
        """Fetches all relevant data from the loadshedding API"""
        status_v3 = self.status_api_version == API_V3
        area_v3 = self.area_api_version == API_V3

        # Quota headers are only as fresh as this cycle's responses
        self.latest_ratelimit = None

        allowance = None
        if not (status_v3 and area_v3):
            # Free on v2 and only needed while any endpoint still uses v2;
            # deprecated on v3 (removed in v3.1)
            allowance = await self.async_get_allowance()

        if status_v3:
            status = await self.async_get_status_v3()
        else:
            status = await self.async_get_status()

        if area_v3:
            area_information = await self.async_get_area_information_v3()
        else:
            area_information = await self.async_get_area_information()

        # Prefer header-derived quota, but only once a v3 endpoint is in
        # play — keeps the all-v2 baseline byte-identical even if v2
        # responses ever start carrying the headers
        if status_v3 or area_v3:
            header_allowance = esp_normalizers.allowance_from_headers(
                self.latest_ratelimit
            )
            if header_allowance:
                allowance = header_allowance

        data = {
            "allowance": allowance,
            "status": status,
            "area_information": area_information,
        }
        return data
