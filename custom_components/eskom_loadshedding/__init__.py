"""
Custom integration to integrate the Eskom Loadshedding Interface with Home Assistant.

For more details about this integration, please refer to
https://github.com/swartjean/ha-eskom-loadshedding
"""

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.core_config import Config
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    API_V2,
    API_V3,
    CONF_API_KEY,
    CONF_AREA_API_VERSION,
    CONF_AREA_NAME,
    CONF_AREA_REGION,
    CONF_SCAN_PERIOD,
    CONF_SCHEDULE_ID,
    CONF_STATUS_API_VERSION,
    CONF_V3_AREA_ID,
    DEFAULT_SCAN_PERIOD,
    DOMAIN,
    PLATFORMS,
    STARTUP_MESSAGE,
)
from .eskom_interface import EskomInterface
from .esp_normalizers import EskomAuthError

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: Config):
    """Setting up this integration using YAML is not supported."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up this integration using UI."""
    if hass.data.get(DOMAIN) is None:
        hass.data.setdefault(DOMAIN, {})
        _LOGGER.info(STARTUP_MESSAGE)

    scan_period = timedelta(
        seconds=entry.options.get(CONF_SCAN_PERIOD, DEFAULT_SCAN_PERIOD)
    )

    # Fetch the configured API key and area ID and create the client
    api_key = entry.options.get(CONF_API_KEY, entry.data.get("api_key"))
    area_id = entry.data.get("area_id")

    status_api_version = entry.options.get(CONF_STATUS_API_VERSION, API_V2)
    area_api_version = entry.options.get(CONF_AREA_API_VERSION, API_V2)
    if area_api_version == API_V3 and not (
        entry.options.get(CONF_SCHEDULE_ID)
        and (entry.options.get(CONF_AREA_NAME) or entry.options.get(CONF_V3_AREA_ID))
    ):
        _LOGGER.warning(
            "area_api_version is v3 but schedule_id and area metadata are not "
            "fully configured; falling back to v2 for the area endpoint"
        )
        area_api_version = API_V2

    session = async_get_clientsession(hass)
    client = EskomInterface(
        session=session,
        api_key=api_key,
        area_id=area_id,
        status_api_version=status_api_version,
        area_api_version=area_api_version,
        v3_area_id=entry.options.get(CONF_V3_AREA_ID),
        schedule_id=entry.options.get(CONF_SCHEDULE_ID),
        v3_area_info={
            "name": entry.options.get(CONF_AREA_NAME, ""),
            "region": entry.options.get(CONF_AREA_REGION, ""),
        },
    )

    coordinator = EskomDataUpdateCoordinator(hass, scan_period, client)
    await coordinator.async_refresh()

    if not coordinator.last_update_success:
        raise ConfigEntryNotReady

    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not entry.update_listeners:
        entry.add_update_listener(async_reload_entry)

    return True


class EskomDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    def __init__(self, hass, scan_period, client: EskomInterface):
        """Initialize."""
        self.client = client

        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=scan_period)

    async def _async_update_data(self):
        """Update data via library."""
        try:
            return await self.client.async_get_data()
        except EskomAuthError as exception:
            # No reauth flow exists yet; keep polling and let the watchdogs
            # own recovery. A future release will trigger reauth instead.
            _LOGGER.error("ESP API rejected the token: %s", exception)
            raise UpdateFailed(exception) from exception
        except Exception as exception:
            raise UpdateFailed(exception) from exception


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Handle removal of an entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id)

    return unloaded


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Reload config entry."""
    await hass.config_entries.async_reload(entry.entry_id)
