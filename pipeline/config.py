"""Paths and YAML configuration shared by the pipeline and the app."""

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
INPUTS = ROOT / "inputs"
RAW = ROOT / "data" / "raw"
PROCESSED = ROOT / "data" / "processed"
LAYERS = PROCESSED / "layers"
WEB = PROCESSED / "web"
CHECKS = PROCESSED / "checks"
EXPORTS = ROOT / "data" / "exports"
DOCS = ROOT / "docs"

SURVEY_PRIVATE = INPUTS / "survey_responses_cleaned.csv"
SURVEY_PUBLIC = PROCESSED / "survey_public.csv"


@lru_cache
def load(name: str) -> dict:
    return yaml.safe_load((CONFIG / f"{name}.yaml").read_text())


AREA = load("area")
BOUNDS = tuple(AREA["bounds"])
CRS = "EPSG:4326"
METRIC = f"EPSG:{AREA['metric_crs']}"
CORE_TOWNS = AREA["core_towns"]
HOME = AREA["home_town"]


def source_info(source_id: str) -> dict:
    return load("sources")[source_id]
