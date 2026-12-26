"""Display-only model selection from the detected CarParams fingerprint."""

# Explicit families avoid matching unrelated names (for example IONIQ 6).
EGO_MODEL_FINGERPRINTS = {
    "HYUNDAI_IONIQ_5": "ioniq5",
    "HYUNDAI_IONIQ_5_PE": "ioniq5",
    "HYUNDAI_IONIQ_5_N": "ioniq5",
    "HYUNDAI_STARIA_4TH_GEN": "staria",
    "HYUNDAI_STARIA_EV": "staria",
    "HYUNDAI_TUCSON_4TH_GEN": "tucson",
    "KIA_CARNIVAL_4TH_GEN": "carnival",
    "KIA_EV9": "ev9",
    "KIA_SORENTO_4TH_GEN": "sorento",
    "KIA_SORENTO_HEV_4TH_GEN": "sorento",
    "KIA_SPORTAGE_5TH_GEN": "sportage",
}

# P/R ego models are normalized to a unit box (see ev6_cluster.obj /
# sorento_cluster.obj headers); these scales restore real size in metres.
# ev6 mirrors cluster_scene.EV6_EGO_*_M. sorento is the MQ4 at
# 2.097 m incl. mirrors x 4.809 m x 1.695 m over its unit-box spans
# (0.95896 x 1.0 x 1.06624).
EGO_MODEL_SCALES = {
    "ev6": (1.88 / 0.878, 4.68, 1.55 / 1.065),
    "sorento": (2.097 / 0.95896, 4.809, 1.695 / 1.06624),
}
DEFAULT_EGO_MODEL_SCALE = (1.82, 4.35, 1.35)


def ego_model_name(car_fingerprint: str) -> str:
    return EGO_MODEL_FINGERPRINTS.get(car_fingerprint, "ev6")


def ego_model_scale(model_name: str) -> tuple[float, float, float]:
    return EGO_MODEL_SCALES.get(model_name, DEFAULT_EGO_MODEL_SCALE)
