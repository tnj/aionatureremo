"""Asynchronous client for the Nature Remo Cloud API."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import aiohttp
from multidict import CIMultiDictProxy

from .exceptions import (
    NatureRemoApiError,
    NatureRemoAuthError,
    NatureRemoConnectionError,
    NatureRemoRateLimitError,
)
from .models import (
    AirconSettings,
    Appliance,
    Device,
    EchonetLiteAppliance,
    Home,
    LightState,
    RateLimit,
    TVState,
    User,
)

API_BASE_URL = "https://api.nature.global"
_TIMEOUT = aiohttp.ClientTimeout(total=30)


class NatureRemoClient:
    """Client for api.nature.global using an injected aiohttp session."""

    def __init__(
        self,
        access_token: str,
        session: aiohttp.ClientSession,
        *,
        base_url: str = API_BASE_URL,
    ) -> None:
        """Initialize the client with a personal access token."""
        self._access_token = access_token
        self._session = session
        self._base_url = base_url.rstrip("/")
        self.rate_limit = RateLimit(limit=None, remaining=None, reset=None)

    async def _request(
        self, method: str, path: str, data: dict[str, str] | None = None
    ) -> Any:
        """Perform a request; POST bodies are form-urlencoded per the API."""
        try:
            response = await self._session.request(
                method,
                f"{self._base_url}{path}",
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Accept": "application/json",
                },
                data=data,
                timeout=_TIMEOUT,
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise NatureRemoConnectionError(
                f"Error connecting to the Nature API: {err}"
            ) from err

        async with response:
            self._track_rate_limit(response.headers)

            if response.status == 401:
                raise NatureRemoAuthError(response.status, "Invalid access token")
            if response.status == 429:
                raise NatureRemoRateLimitError(
                    response.status,
                    "API rate limit exceeded",
                    reset=self.rate_limit.reset,
                )
            if response.status >= 400:
                body = await response.text()
                raise NatureRemoApiError(response.status, body[:200])

            text = await response.text()
            return json.loads(text) if text else None

    def _track_rate_limit(self, headers: CIMultiDictProxy[str]) -> None:
        """Update rate limit state from response headers, if present."""

        def _int_header(name: str) -> int | None:
            try:
                return int(headers[name])
            except (KeyError, ValueError):
                return None

        limit = _int_header("X-Rate-Limit-Limit")
        remaining = _int_header("X-Rate-Limit-Remaining")
        reset = _int_header("X-Rate-Limit-Reset")
        if limit is not None or remaining is not None or reset is not None:
            self.rate_limit = RateLimit(limit=limit, remaining=remaining, reset=reset)

    async def get_user(self) -> User:
        """Return the account that owns the access token."""
        return User.from_dict(await self._request("GET", "/1/users/me"))

    async def get_devices(self) -> list[Device]:
        """Return all Nature Remo devices on the account."""
        data = await self._request("GET", "/1/devices")
        return [Device.from_dict(item) for item in data]

    async def get_homes(self) -> list[Home]:
        """Return all homes the account belongs to."""
        data = await self._request("GET", "/1/homes")
        return [Home.from_dict(item) for item in data or []]

    async def get_home_devices(self, home_id: str) -> list[Device]:
        """Return the Nature Remo devices in one home."""
        data = await self._request("GET", f"/1/homes/{home_id}/devices")
        return [Device.from_dict(item) for item in data or []]

    async def set_temperature_offset(self, device_id: str, offset: int) -> Device:
        """Set the temperature offset (device-specific integer steps)."""
        data = await self._request(
            "POST",
            f"/1/devices/{device_id}/temperature_offset",
            data={"offset": str(offset)},
        )
        return Device.from_dict(data)

    async def set_humidity_offset(self, device_id: str, offset: int) -> Device:
        """Set the humidity offset (device-specific integer steps)."""
        data = await self._request(
            "POST",
            f"/1/devices/{device_id}/humidity_offset",
            data={"offset": str(offset)},
        )
        return Device.from_dict(data)

    async def get_appliances(self) -> list[Appliance]:
        """Return all appliances on the account."""
        data = await self._request("GET", "/1/appliances")
        return [Appliance.from_dict(item) for item in data]

    async def set_aircon_settings(
        self,
        appliance_id: str,
        *,
        operation_mode: str | None = None,
        temperature: str | None = None,
        air_volume: str | None = None,
        air_direction: str | None = None,
        air_direction_h: str | None = None,
        button: str | None = None,
        temperature_unit: str | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> AirconSettings:
        """Update AC settings; only provided fields are sent.

        extra entries are serialized as extra.$id=$value form fields
        (device-specific remote-side state such as autoclean); pass the
        current AirconSettings.extra back to preserve it across sends.
        """
        params = {
            "operation_mode": operation_mode,
            "temperature": temperature,
            "air_volume": air_volume,
            "air_direction": air_direction,
            "air_direction_h": air_direction_h,
            "button": button,
            "temperature_unit": temperature_unit,
        }
        form = {key: value for key, value in params.items() if value is not None}
        if extra:
            for extra_id, extra_value in extra.items():
                form[f"extra.{extra_id}"] = extra_value
        data = await self._request(
            "POST",
            f"/1/appliances/{appliance_id}/aircon_settings",
            data=form,
        )
        return AirconSettings.from_dict(data or {})

    async def set_floor_heater_settings(
        self,
        appliance_id: str,
        *,
        operation_mode: str | None = None,
        temperature: str | None = None,
        button: str | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> Appliance:
        """Update floor heater settings; only provided fields are sent.

        Unlike aircon_settings, the response body is the whole updated
        Appliance object. Power on by sending operation_mode (the stored
        button becomes ""); power off with button="power-off". The server
        clamps out-of-range temperatures to the current mode's list
        (never a 4xx). extra entries are serialized as extra.$id=$value
        form fields, and extras not resent are cleared (same rule as
        aircon), so pass the current settings.extra back on every write.
        """
        params = {
            "operation_mode": operation_mode,
            "temperature": temperature,
            "button": button,
        }
        form = {key: value for key, value in params.items() if value is not None}
        if extra:
            for extra_id, extra_value in extra.items():
                form[f"extra.{extra_id}"] = extra_value
        data = await self._request(
            "POST",
            f"/1/appliances/{appliance_id}/floor_heater_settings",
            data=form,
        )
        if not data:
            raise NatureRemoApiError(200, "Empty floor_heater_settings response body")
        return Appliance.from_dict(data)

    async def send_tv_button(self, appliance_id: str, button: str) -> TVState:
        """Press a TV button and return the new TV state."""
        data = await self._request(
            "POST", f"/1/appliances/{appliance_id}/tv", data={"button": button}
        )
        return TVState.from_dict(data or {})

    async def send_light_button(self, appliance_id: str, button: str) -> LightState:
        """Press a light button and return the new light state."""
        data = await self._request(
            "POST", f"/1/appliances/{appliance_id}/light", data={"button": button}
        )
        return LightState.from_dict(data or {})

    async def send_light_projector_button(self, appliance_id: str, button: str) -> None:
        """Press a light projector button (a LightProjectorButton name).

        The API returns 200 with an empty JSON object; there is no
        projector state anywhere, so the body is ignored.
        """
        await self._request(
            "POST",
            f"/1/appliances/{appliance_id}/light_projector",
            data={"button": button},
        )

    async def send_signal(self, signal_id: str) -> None:
        """Send a learned IR signal."""
        await self._request("POST", f"/1/signals/{signal_id}/send")

    async def get_echonetlite_appliances(self) -> list[EchonetLiteAppliance]:
        """Return ECHONET Lite appliances with their collected EPC values.

        Nature Remo E API. EPCs are lowercase hex strings here, unlike the
        decimal ints in the classic appliance payload's
        echonetlite_properties.
        """
        data = await self._request("GET", "/1/echonetlite/appliances")
        items = (data or {}).get("appliances") or []
        return [EchonetLiteAppliance.from_dict(item) for item in items]

    async def request_echonetlite_refresh(
        self, appliance_id: str, epcs: Sequence[str]
    ) -> None:
        """Ask the Remo E to fetch fresh values for 1-12 EPCs.

        The API blocks for the device round trip (~2 s observed) and then
        answers 202; refreshed EPCs appear in get_echonetlite_appliances()
        from the next call on, permanently. The write-side ``set`` endpoint
        (a paid Nature option) is deliberately not implemented.
        """
        if not 1 <= len(epcs) <= 12:
            raise ValueError("epcs must contain between 1 and 12 EPC codes")
        await self._request(
            "POST",
            f"/1/echonetlite/appliances/{appliance_id}/refresh",
            data={"epc": ",".join(epcs)},
        )
