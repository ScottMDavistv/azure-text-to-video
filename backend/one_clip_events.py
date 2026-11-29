"""Fixed mapping for later monitoring integration; no exporter or raw payloads."""
MAPPING = {
    'one_clip_pending': ('journey','processing'),
    'one_clip_artifact_verified': ('render','success'),
    'one_clip_completed': ('journey','playable'),
    'one_clip_held': ('recovery','requires_attention'),
}


def monitoring_event(category):
    if type(category) is not str or category not in MAPPING:
        return None
    family,outcome=MAPPING[category]
    return {'event':'video_operational_v1','family':family,'category':outcome}
