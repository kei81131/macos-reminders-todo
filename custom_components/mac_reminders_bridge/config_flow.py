"""Set up one Mac and configure list selection in Home Assistant."""
import secrets
import uuid
from urllib.parse import urlsplit
from ipaddress import IPv4Address

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.network import NoURLAvailableError, get_url

from . import DOMAIN, OPT_SHOW_EDITOR, OPT_SHOW_NATIVE_HISTORY
from .protocol import MAX_LISTS


def valid_base(text):
    try:
        p = urlsplit(text.rstrip("/"))
        if (p.path or p.query or p.fragment or p.username is not None or p.password is not None
            or not p.hostname or any(c.isspace() or c in "\\%?#" for c in text)
            or (p.port is not None and not 1 <= p.port <= 65535)):
            return False
        if p.scheme == "https":
            return True
        if p.scheme != "http":
            return False
        a, b, *_ = IPv4Address(p.hostname).packed
        return a == 10 or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31)
    except ValueError:
        return False


class BridgeConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return BridgeOptions()

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        try:
            default = get_url(self.hass, allow_cloud=False, allow_external=False)
        except NoURLAvailableError:
            default = ""
        errors = {}
        if user_input is not None:
            base = user_input["base"].strip().rstrip("/")
            if valid_base(base):
                return self.async_create_entry(title="Mac iCloud Reminders", data={
                    "base": base, "webhook_id": secrets.token_hex(32),
                })
            errors["base"] = "invalid_base"
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("base", default=user_input["base"] if user_input is not None else default): str,
        }), errors=errors)


class BridgeOptions(config_entries.OptionsFlow):
    _token = None

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["pair", "lists", "sidebar", "native_history"])

    async def async_step_sidebar(self, user_input=None):
        options = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(title="", data={**options, OPT_SHOW_EDITOR: user_input[OPT_SHOW_EDITOR]})
        return self.async_show_form(step_id="sidebar", data_schema=vol.Schema({
            vol.Required(OPT_SHOW_EDITOR, default=options.get(OPT_SHOW_EDITOR) is True): selector.BooleanSelector(),
        }))

    async def async_step_native_history(self, user_input=None):
        options = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(title="", data={**options, OPT_SHOW_NATIVE_HISTORY: user_input[OPT_SHOW_NATIVE_HISTORY]})
        return self.async_show_form(step_id="native_history", data_schema=vol.Schema({
            vol.Required(OPT_SHOW_NATIVE_HISTORY, default=options.get(OPT_SHOW_NATIVE_HISTORY) is True): selector.BooleanSelector(),
        }))

    async def async_step_pair(self, user_input=None):
        bridge = self.config_entry.runtime_data
        if bridge.key is not None:
            return self.async_abort(reason="mac_already_paired")
        if self._token is None or not bridge.pair_valid(self._token):
            self._token = bridge.issue_pairing(secrets.token_hex(32))
        entry = self.config_entry.data
        uri = f"{entry['base']}/api/webhook/{entry['webhook_id']}#{self._token}"
        return self.async_show_form(step_id="pair", data_schema=vol.Schema({}),
                                    description_placeholders={"uri": uri})

    async def async_step_lists(self, user_input=None):
        entry, errors = self.config_entry, {}
        bridge = entry.runtime_data
        if not bridge.online:
            return self.async_abort(reason="mac_offline")
        names = {**entry.options.get("names", {}), **bridge.catalog}
        options = [{"value": k, "label": f"{name} [{k[:6]}]" + (" (not on Mac)" if k not in bridge.catalog else "")}
                   for k, name in sorted(names.items(), key=lambda kv: (kv[1].casefold(), kv[0]))]
        if user_input is not None:
            selected, write = set(user_input["selected"]), set(user_input["write"])
            edit = set(user_input.get("edit", []))
            move = set(user_input.get("move", []))
            if not (write | edit | move) <= selected or not selected <= names.keys() or len(selected) > MAX_LISTS:
                errors["base"] = "invalid_selection"
            else:
                return self.async_create_entry(title="", data={**entry.options, "names": {k: names[k] for k in sorted(selected)},
                    "write": sorted(write), "edit": sorted(edit), "move": sorted(move), "policy": uuid.uuid4().hex})
        multi = selector.SelectSelector(selector.SelectSelectorConfig(options=options, multiple=True, mode=selector.SelectSelectorMode.DROPDOWN))
        return self.async_show_form(step_id="lists", data_schema=vol.Schema({
            vol.Required("selected", default=list(entry.options.get("names", {}))): multi,
            vol.Required("write", default=list(entry.options.get("write", []))): multi,
            vol.Required("edit", default=list(entry.options.get("edit", []))): multi,
            vol.Required("move", default=list(entry.options.get("move", []))): multi,
        }), errors=errors)
