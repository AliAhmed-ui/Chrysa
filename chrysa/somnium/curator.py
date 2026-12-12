"""Local recommendations based on explicit feedback and actual playback."""

from __future__ import annotations

from datetime import datetime
from math import exp

from . import cinema

ENABLED = "somnium.curator_enabled"
SINCE = "somnium.curator_since"
COLLECTIONS = ("Tonight’s Selection", "Under 90 Minutes", "Worth Revisiting", "Something Different")


def recommend(movies, profiles: dict, feedback: dict, views: dict, collection: str, now: float,
              cutoff: float, tags, limit: int = 8):
    tastes = []
    current_hour = datetime.fromtimestamp(now).hour
    for media in movies:
        vote = feedback.get(media.id, 0)
        recent_watches = views.get(media.id, [])
        watched = media.last_watched or 0.0
        finished = media.is_finished and watched >= cutoff
        if vote > 0 or finished or any(seconds >= 0.7 * media.total_duration > 0 for _, seconds in recent_watches):
            hour = datetime.fromtimestamp(watched or now).hour
            distance = min(abs(current_hour - hour), 24 - abs(current_hour - hour))
            # A completed title is a weak positive signal. A stopped title is no signal.
            weight = (2.5 if vote > 0 else 1.0) + 0.2 * min(len(recent_watches), 4) + 0.15 * (distance <= 2)
            if vote >= 0 and profiles.get(media.id):
                tastes.append((weight, watched, media, profiles[media.id]))
    tastes.sort(key=lambda item: (item[0], item[1]), reverse=True)
    scored = []
    for media in movies:
        if feedback.get(media.id, 0) < 0 or not media.exists:
            continue
        if collection == "Under 90 Minutes":
            if 0 < media.total_duration < 5400 and not media.is_finished:
                scored.append((1.0 - media.total_duration / 10000, media, f"{round(media.total_duration / 60)} minutes"))
            continue
        if collection == "Worth Revisiting":
            watched = media.last_watched or 0.0
            if media.is_finished and watched >= cutoff and now - watched >= 30 * 86400:
                score = 1.0 + 0.2 * feedback.get(media.id, 0) + min(now - watched, 365 * 86400) / (365 * 86400)
                scored.append((score, media, "Completed more than a month ago"))
            continue
        profile = profiles.get(media.id)
        if media.is_finished or not profile:
            continue
        comparisons = []
        for weight, _, anchor, known in tastes[:8]:
            if media.id != anchor.id:
                score, evidence = cinema.similarity(profile, known, set(tags(media.id, profile)) & set(tags(anchor.id, known)))
                if evidence:
                    comparisons.append((score * weight, score, anchor, evidence[0]))
        if not comparisons:
            continue
        _, similarity, anchor, evidence = max(comparisons, key=lambda result: result[0])
        if collection == "Something Different":
            if similarity < 0.82:
                scored.append((1.0 - similarity, media, f"A change of style from {anchor.title}"))
        elif similarity >= 0.69:
            runtime_penalty = abs(media.total_duration - anchor.total_duration) / 9000
            score = similarity * exp(-runtime_penalty * 0.25)
            scored.append((score, media, f"{evidence} to {anchor.title}"))
    scored.sort(key=lambda result: (-result[0], result[1].title.casefold()))
    diverse, deferred, decades = [], [], set()
    for _score, media, reason in scored:
        decade = media.year // 10 if media.year else None
        if decade is not None and decade in decades:
            deferred.append((media, reason))
        else:
            diverse.append((media, reason))
            decades.add(decade)
    return (diverse + deferred)[:limit]
