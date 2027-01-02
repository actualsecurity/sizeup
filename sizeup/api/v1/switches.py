"""The switches of /api/v1 (#619, docs/mobile-api.md "Sharing the production hub"): the master switch ([mobile]
enabled, off by default) and one flag per feature. Both are checked on every request. Nothing here reads a database
or a key: the hub's config says whether mobile is on, and it is read at start, so a change needs a restart (no app
release). The flags are code-driven until a feature's pull request wires a source for them."""
from __future__ import annotations

from typing import Callable, Mapping

DEFAULT_MAX_REQUESTS, DEFAULT_MAX_STREAMS = 8, 128     # v1's share of concurrent requests and open streams (a phone each)

# The app's feature flags, as `meta.features` reports them. Each stays off until its pull request is proven: the
# route table names the one a route needs (routes.Route.flag).
# There is no "writes" flag on purpose: the app is a situational-awareness tool and nothing can turn writes on
# (the owner's rule, docs/mobile-api.md "Scope"; tests/test_api_v1_readonly.py).
FEATURES = ("auth", "reads", "stream", "push", "media", "responders", "incoming_page", "rigs", "rig_choice", "around", "lookup",
            "listen", "documents", "site_info", "auto_answers",
            "profiles", "area", "dispatching", "listen_clips",
            "response_location", "rig_follow", "chief_cars",
            "driver_lists", "manning", "alert_times", "alert_arrivals", "rig_signs",
            "map_objects", "map_outlines",
            "map_base")


class Switches:
    """enabled(): the master switch. features(): which flags are on (none today: each pull request that builds a
    feature turns its flag on here, behind the master switch). max_requests / max_streams: the caps in limits.py."""

    def __init__(self, enabled: Callable[[], bool] | None = None,
                 features: Callable[[], Mapping[str, bool]] | None = None,
                 max_requests: int = DEFAULT_MAX_REQUESTS, max_streams: int = DEFAULT_MAX_STREAMS):
        self._enabled = enabled or (lambda: False)
        self._features = features or (lambda: {})
        self.max_requests, self.max_streams = max_requests, max_streams

    def enabled(self) -> bool:
        try:
            return self._enabled() is True
        except Exception:        # a broken switch is an off switch
            return False

    def features(self) -> dict[str, bool]:
        """Every flag, effective: off when the master switch is off."""
        if not self.enabled():
            return {f: False for f in FEATURES}
        try:
            on = self._features()
        except Exception:
            on = {}
        # alert_arrivals has no switch of its own: this hub reads received_by wherever it reads alert times (#1764)
        return {f: on.get("alert_times" if f == "alert_arrivals" else f) is True for f in FEATURES}

    def allows(self, flag: str) -> bool:
        """May a route needing `flag` be served? "" = no flag (meta, which the handler lets through with mobile off)."""
        return self.features().get(flag, False) if flag else True
