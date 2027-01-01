"""Helpers for reading and applying NetBox choice-field metadata."""

import requests
from pynetbox.core.query import ContentError, Request, RequestError

from nbcli.core.utils import options_action_fields


class ChoiceNormalizer:
    """Normalize choice display labels to API values for an endpoint."""

    def __init__(self, netbox, logger):
        """Initialize ChoiceNormalizer object."""
        self.netbox = netbox
        self.logger = logger
        cache = getattr(netbox.nbcli, "_nbcli_choices_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            netbox.nbcli._nbcli_choices_cache = cache
        self.cache = cache

    def _raw_choices(self, ep, model):
        """Read choice metadata directly from body-wrapped OPTIONS responses."""
        try:
            options = Request(
                base=ep.url,
                token=self.netbox.token,
                http_session=self.netbox.http_session,
            ).options()
        except (
            AttributeError,
            ContentError,
            RequestError,
            ValueError,
            requests.RequestException,
        ) as exc:
            self.logger.debug("Could not inspect raw choices for %s: %s", model, exc)
            return {}

        fields = options_action_fields(options) or {}
        return {
            key: meta["choices"]
            for key, meta in fields.items()
            if isinstance(meta, dict) and "choices" in meta
        }

    def choices(self, ep, model):
        """Return endpoint choice metadata, if the API exposes it."""
        if model in self.cache:
            return self.cache[model]

        try:
            choices = ep.choices()
        except (
            AttributeError,
            ContentError,
            RequestError,
            ValueError,
            requests.RequestException,
        ) as exc:
            self.logger.debug("Could not inspect choices for %s: %s", model, exc)
            choices = {}

        choices = choices if isinstance(choices, dict) else {}
        if not choices:
            choices = self._raw_choices(ep, model)
        self.cache[model] = choices
        return choices

    @staticmethod
    def entries(choices):
        """Normalize supported OPTIONS choice shapes to a list of mappings."""
        if isinstance(choices, dict):
            if "value" in choices or "label" in choices:
                return [choices]
            entries = []
            for choice_key, choice in choices.items():
                if isinstance(choice, dict):
                    normalized = dict(choice)
                    normalized.setdefault("value", choice_key)
                    entries.append(normalized)
                else:
                    entries.append({"value": choice_key, "label": str(choice)})
            return entries
        if isinstance(choices, list):
            return [choice for choice in choices if isinstance(choice, dict)]
        return []

    def normalize(self, ep, model, key, value):
        """Map a choice field display label back to its API value."""
        if not isinstance(value, str) or not value:
            return value

        entries = self.entries(self.choices(ep, model).get(key))
        if not entries:
            return value

        for choice in entries:
            if choice.get("value") == value:
                return value
        for choice in entries:
            choice_label = choice.get("label") or choice.get("display_name")
            if choice_label == value:
                return choice.get("value", value)

        folded = value.casefold()
        for choice in entries:
            choice_value = choice.get("value")
            choice_label = choice.get("label") or choice.get("display_name")
            if (choice_value is not None and str(choice_value).casefold() == folded) or (
                choice_label is not None and str(choice_label).casefold() == folded
            ):
                return choice.get("value", value)
        return value
