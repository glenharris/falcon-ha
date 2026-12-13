"""Config flow for Falcon (mDNS discovery summary, manual IP, all-discovered, auth toggle)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from ipaddress import ip_address
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .aiofalcon import (
    DiscoveredFalcon,
    FalconAuthError,
    FalconError,
    FalconIdentityError,
    FalconUnsupportedApiError,
    http_rpc_call,
    name_from_config,
    parse_mdns_properties,
    probe_device,
    unique_id_from_device_id,
    validate_device_info,
)
from .const import (
    AUTH_ENABLED,
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    DEFAULT_WS_PORT,
    DOMAIN,
    MDNS_BROWSE_TIMEOUT_SECONDS,
    MDNS_SERVICE_TYPE,
)
from .utils import (
    DiscoverySummary,
    classify_discovered_devices,
    entry_unique_id,
    format_discovery_table_markdown,
    normalize_host,
)

ACTION_RESCAN = "__rescan__"
ACTION_MANUAL = "__manual__"
ACTION_ALL_DISCOVERED = "__all_discovered__"
ACTION_BACK = "__back__"

_LOGGER = logging.getLogger(__name__)


def _routable_address(addresses: list[str]) -> str | None:
    """First address that is not link-local, as HA's own zeroconf discovery picks `host`.

    zeroconf lists IPv4 before IPv6, so this prefers IPv4. A link-local IPv6 address only works
    with its interface scope, which a URL host can't carry reliably, so it is skipped.
    """
    for addr in addresses:
        ip = ip_address(addr)
        if not ip.is_link_local and not ip.is_unspecified:
            return addr
    return None


class FalconConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Falcon."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: list[DiscoveredFalcon] = []
        self._selected_host: str | None = None
        self._selected_port: int = DEFAULT_WS_PORT
        self._selected_mac: str | None = None
        self._selected_name: str | None = None
        self._reauth_entry: ConfigEntry | None = None

    def _configured_entries_by_mac(self) -> dict[str, ConfigEntry]:
        entries: dict[str, ConfigEntry] = {}
        for entry in self._async_current_entries():
            if entry.unique_id:
                try:
                    entries[unique_id_from_device_id(entry.unique_id)] = entry
                except ValueError:
                    entries[entry.unique_id.lower()] = entry
        return entries

    def _abort_if_device_configured(self, mac: str, updates: dict[str, Any] | None = None) -> None:
        """Abort when this MAC already has an entry, whatever unique_id form that entry holds.

        Like `_abort_if_unique_id_configured`, `updates` (a new host or port from discovery)
        are written to the entry and a loaded or retrying entry is reloaded.
        """
        entry = self._configured_entries_by_mac().get(mac)
        if entry is None:
            return
        if updates:
            changed = self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, **updates}
            )
            if changed and entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_RETRY):
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
        raise AbortFlow("already_configured")

    async def _async_scan_mdns(self) -> list[DiscoveredFalcon]:
        """Browse _falcon._tcp.local. for MDNS_BROWSE_TIMEOUT_SECONDS via HA's zeroconf."""
        try:
            from homeassistant.components import zeroconf as ha_zeroconf
            from zeroconf import ServiceStateChange
            from zeroconf.asyncio import AsyncServiceBrowser
        except Exception:  # pragma: no cover - zeroconf optional in minimal envs
            return []

        aiozc = await ha_zeroconf.async_get_async_instance(self.hass)
        found: dict[str, DiscoveredFalcon] = {}

        async def _resolve(service_type: str, name: str) -> None:
            info = await aiozc.async_get_service_info(service_type, name, timeout=2000)
            if info is None:
                return
            host = _routable_address(info.parsed_addresses())
            if host is None:
                return
            try:
                dev = parse_mdns_properties(
                    host,
                    info.port or DEFAULT_WS_PORT,
                    info.properties,
                    name=name.removesuffix(f".{service_type}"),
                )
            except ValueError:
                return
            found[dev.unique_id] = dev

        def _on_state_change(
            zeroconf: Any,
            service_type: str,
            name: str,
            state_change: ServiceStateChange,
        ) -> None:
            if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
                self.hass.async_create_task(_resolve(service_type, name))

        browser = AsyncServiceBrowser(
            aiozc.zeroconf, [MDNS_SERVICE_TYPE], handlers=[_on_state_change]
        )
        try:
            await asyncio.sleep(MDNS_BROWSE_TIMEOUT_SECONDS)
        finally:
            await browser.async_cancel()

        return list(found.values())

    def _build_summary(self) -> DiscoverySummary:
        configured = self._configured_entries_by_mac()
        return classify_discovered_devices(self._discovered, list(configured.keys()))

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Start setup by browsing mDNS for Falcons, then show the re-runnable summary."""
        self._discovered = await self._async_scan_mdns()
        return await self.async_step_summary()

    async def async_step_summary(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show new/added/removed summary with Rescan, Manual IP, and All Discovered actions."""
        summary = self._build_summary()

        if user_input is not None:
            choice = user_input["selection"]
            if choice == ACTION_RESCAN:
                self._discovered = await self._async_scan_mdns()
                return await self.async_step_summary()
            if choice == ACTION_MANUAL:
                return await self.async_step_manual()
            if choice == ACTION_ALL_DISCOVERED:
                return await self.async_step_all_discovered()

            for dev in summary.new:
                if dev.unique_id == choice:
                    return await self._async_probe_and_create(dev.host, dev.port)

        options: dict[str, str] = {}
        for dev in summary.new:
            label = dev.name or f"Falcon {dev.unique_id[-6:]}"
            options[dev.unique_id] = f"{label} ({dev.host}) [new]"
        options[ACTION_ALL_DISCOVERED] = "View all discovered devices"
        options[ACTION_RESCAN] = "Rescan network"
        options[ACTION_MANUAL] = "Add by IP address or hostname"

        return self.async_show_form(
            step_id="summary",
            data_schema=vol.Schema({vol.Required("selection"): vol.In(options)}),
            description_placeholders={
                "new_count": str(len(summary.new)),
                "added_count": str(len(summary.added)),
                "removed_count": str(len(summary.removed_macs)),
            },
        )

    async def async_step_all_discovered(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Separate page listing every discovered Falcon with tags and a markdown table."""
        configured = self._configured_entries_by_mac()
        configured_names = {mac: entry.title for mac, entry in configured.items()}
        summary = self._build_summary()

        if user_input is not None:
            choice = user_input["selection"]
            if choice == ACTION_BACK:
                return await self.async_step_summary()
            if choice == ACTION_RESCAN:
                self._discovered = await self._async_scan_mdns()
                return await self.async_step_all_discovered()
            for dev in summary.new:
                if dev.unique_id == choice:
                    return await self._async_probe_and_create(dev.host, dev.port)
            return await self.async_step_summary()

        options: dict[str, str] = {}
        for dev, tag in summary.all_discovered:
            label = dev.name or f"Falcon {dev.unique_id[-6:]}"
            options[dev.unique_id] = f"{label} ({dev.host}) [{tag}]"
        options[ACTION_BACK] = "Back to summary"
        options[ACTION_RESCAN] = "Rescan network"

        return self.async_show_form(
            step_id="all_discovered",
            data_schema=vol.Schema({vol.Required("selection"): vol.In(options)}),
            description_placeholders={
                "table": format_discovery_table_markdown(summary, configured_names),
            },
        )

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Add a Falcon device manually by IP address or hostname."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = normalize_host(user_input[CONF_HOST])
            port = int(user_input.get(CONF_PORT, DEFAULT_WS_PORT))
            result = await self._async_probe_and_create(host, port, errors=errors)
            if result is not None:
                return result

        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST): str,
                    vol.Optional(CONF_PORT, default=DEFAULT_WS_PORT): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=65535)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        """Handle automatic _falcon._tcp.local. discovery."""
        try:
            dev = parse_mdns_properties(
                discovery_info.host,
                discovery_info.port or DEFAULT_WS_PORT,
                discovery_info.properties,
                name=discovery_info.name.removesuffix(f".{MDNS_SERVICE_TYPE}"),
            )
        except ValueError:
            return self.async_abort(reason="invalid_discovery_info")

        await self.async_set_unique_id(entry_unique_id(dev.unique_id))
        self._abort_if_device_configured(
            dev.unique_id, updates={CONF_HOST: dev.host, CONF_PORT: dev.port}
        )

        self._selected_host = dev.host
        self._selected_port = dev.port
        self._selected_mac = dev.unique_id
        self._selected_name = dev.name or f"Falcon {dev.unique_id[-6:]}"
        self.context["title_placeholders"] = {"name": self._selected_name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding a zeroconf-discovered Falcon device."""
        if user_input is not None and self._selected_host is not None:
            return await self._async_probe_and_create(self._selected_host, self._selected_port)

        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders={
                "name": self._selected_name or "",
                "host": self._selected_host or "",
            },
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect credentials when AUTH_ENABLED is True and device returned 401."""
        errors: dict[str, str] = {}
        if user_input is not None and self._selected_host is not None:
            result = await self._async_probe_and_create(
                self._selected_host,
                self._selected_port,
                username=user_input.get(CONF_USERNAME),
                password=user_input.get(CONF_PASSWORD),
                errors=errors,
            )
            if result is not None:
                return result

        return self.async_show_form(
            step_id="credentials",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_USERNAME, default="admin"): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
            description_placeholders={"host": self._selected_host or ""},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauth flow when AUTH_ENABLED is True."""
        if not AUTH_ENABLED:
            return self.async_abort(reason="auth_disabled")
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-enter credentials for an existing Falcon config entry."""
        if not AUTH_ENABLED or self._reauth_entry is None:
            return self.async_abort(reason="auth_disabled")

        errors: dict[str, str] = {}
        host = self._reauth_entry.data[CONF_HOST]
        port = int(self._reauth_entry.data.get(CONF_PORT, DEFAULT_WS_PORT))

        if user_input is not None:
            session = async_get_clientsession(self.hass)
            try:
                await probe_device(
                    host,
                    port=port,
                    session=session,
                    password=user_input[CONF_PASSWORD],
                )
            except FalconAuthError:
                errors["base"] = "invalid_auth"
            except FalconError as err:
                _LOGGER.warning("Falcon probe of %s:%s failed: %s", host, port, err)
                errors["base"] = "cannot_connect"
            else:
                new_data = {
                    **self._reauth_entry.data,
                    CONF_USERNAME: user_input.get(CONF_USERNAME, "admin"),
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
                return self.async_update_reload_and_abort(self._reauth_entry, data=new_data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_USERNAME, default="admin"): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
            description_placeholders={"host": host},
        )

    async def _async_probe_and_create(
        self,
        host: str,
        port: int,
        *,
        username: str | None = None,
        password: str | None = None,
        errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult | None:
        """Probe device over HTTP POST /rpc and create entry (or route to credentials)."""
        self._selected_host = host
        self._selected_port = port
        session = async_get_clientsession(self.hass)
        try:
            info = await probe_device(host, port=port, session=session, password=password)
        except FalconAuthError:
            if AUTH_ENABLED:
                if password is None:
                    return await self.async_step_credentials()
                if errors is not None:
                    errors["base"] = "invalid_auth"
                    return None
                return self.async_abort(reason="invalid_auth")
            if errors is not None:
                errors["base"] = "invalid_auth"
                return None
            return self.async_abort(reason="invalid_auth")
        except FalconError as err:
            _LOGGER.warning("Falcon probe of %s:%s failed: %s", host, port, err)
            if errors is not None:
                errors["base"] = "cannot_connect"
                return None
            return self.async_abort(reason="cannot_connect")

        # GetDeviceInfo `id` (`falcon-<mac12>`) is authoritative,
        # with `mac` as the fallback, and `api` must be a version this integration knows.
        try:
            mac = validate_device_info(info)
        except FalconIdentityError:
            if errors is not None:
                errors["base"] = "invalid_device_info"
                return None
            return self.async_abort(reason="invalid_device_info")
        except FalconUnsupportedApiError:
            if errors is not None:
                errors["base"] = "unsupported_api"
                return None
            return self.async_abort(reason="unsupported_api")

        await self.async_set_unique_id(entry_unique_id(mac))
        self._abort_if_device_configured(mac)

        # Same name order as the device: GetConfig sys.name, GetDeviceInfo name, Falcon <mac6>.
        try:
            cfg = await http_rpc_call(
                host, "Falcon.GetConfig", port=port, session=session, password=password
            )
            name = name_from_config(cfg)
        except FalconError:
            name = None
        if not name:
            info_name = info.get("name")
            name = info_name.strip() if isinstance(info_name, str) and info_name.strip() else None
        title = name or f"Falcon {mac[-6:]}"
        data: dict[str, Any] = {CONF_HOST: host, CONF_PORT: port, CONF_MAC: mac}
        if AUTH_ENABLED and password is not None:
            data[CONF_USERNAME] = username or "admin"
            data[CONF_PASSWORD] = password
        return self.async_create_entry(title=title, data=data)
