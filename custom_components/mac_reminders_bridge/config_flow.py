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

from . import DOMAIN, OPT_ATTRIBUTE_LISTS, OPT_SHOW_EDITOR, OPT_SHOW_NATIVE_HISTORY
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
        return self.async_show_menu(step_id="init", menu_options=[
            "pair", "lists", "sidebar", "native_history", "attributes",
        ])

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

    async def async_step_attributes(self, user_input=None):
        entry = self.config_entry
        bridge = entry.runtime_data
        names = {slot: bridge.catalog.get(slot, name) for slot, name in bridge.selection.items()}
        if not names:
            return self.async_abort(reason="no_synced_lists")
        errors = {}
        if user_input is not None:
            selected = user_input.get(OPT_ATTRIBUTE_LISTS, [])
            if isinstance(selected, list) and all(isinstance(k, str) and k in names for k in selected):
                return self.async_create_entry(title="", data={
                    **entry.options, OPT_ATTRIBUTE_LISTS: sorted(set(selected)),
                })
            errors["base"] = "invalid_attribute_lists"
        choices = [{"value": k, "label": f"{name} [{k[:6]}]"}
                   for k, name in sorted(names.items(), key=lambda kv: (kv[1].casefold(), kv[0]))]
        multi = selector.SelectSelector(selector.SelectSelectorConfig(
            options=choices, multiple=True, mode=selector.SelectSelectorMode.LIST))
        # Suggested (not required/defaulted) so the user can clear all selections.
        enabled = sorted(bridge.attribute_lists)
        return self.async_show_form(step_id="attributes", data_schema=vol.Schema({
            vol.Optional(OPT_ATTRIBUTE_LISTS, description={"suggested_value": enabled}): multi,
        }), errors=errors)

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
            selected = set(user_input["selected"])
            if len(selected) > MAX_LISTS or not selected <= names.keys():
                errors["base"] = "invalid_selection"
            else:
                slots = sorted(selected)
                return self.async_create_entry(title="", data={
                    **entry.options,
                    "names": {slot: names[slot] for slot in slots},
                    # Re-selecting a list later must not silently re-enable its attributes.
                    OPT_ATTRIBUTE_LISTS: sorted(selected.intersection(bridge.attribute_lists)),
                    "write": slots,
                    "edit": slots.copy(),
                    "move": slots.copy(),
                    "policy": uuid.uuid4().hex,
                })
        multi = selector.SelectSelector(selector.SelectSelectorConfig(options=options, multiple=True, mode=selector.SelectSelectorMode.DROPDOWN))
        return self.async_show_form(step_id="lists", data_schema=vol.Schema({
            vol.Required("selected", default=list(entry.options.get("names", {}))): multi,
        }), errors=errors)
