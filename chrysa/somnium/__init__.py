"""Somnium: Chrysa's local cinematic intelligence.

The heavy lifting happens in a separate native process (``native/somnium-worker``, C++23) that Chrysa
starts on demand and talks to over stdin/stdout. This package is everything on Chrysa's side of that
line: the intelligence database (:mod:`.store`), the worker process (:mod:`.worker`), the resource
policy (:mod:`.resources`) and the coordinator that ties them together (:mod:`.engine`). Nothing here is
imported by the acquisition or playback code, and nothing there waits for it.
"""

ENABLED_SETTING = "somnium.enabled"
MODE_SETTING = "somnium.mode"
SPOILER_SETTING = "somnium.spoiler_protection"

MODES = ("automatic", "idle", "balanced", "performance", "paused")
MODE_LABELS = {
    "automatic": "Automatic",
    "idle": "Idle Only",
    "balanced": "Balanced",
    "performance": "Performance",
    "paused": "Paused",
}
