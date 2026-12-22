"""
Change Detection Data Models & Configuration.
Defines deterministic detection types, lifecycle statuses, and threshold configuration.
"""

from enum import Enum
from dataclasses import dataclass
from typing import Optional


class DetectionType(str, Enum):
    VOLUME_SPIKE = "VOLUME_SPIKE"
    NEW_SOURCE = "NEW_SOURCE"
    NEW_ENTITY = "NEW_ENTITY"
    PLATFORM_SHIFT = "PLATFORM_SHIFT"
    NARRATIVE_ACTIVITY = "NARRATIVE_ACTIVITY"
    CONTENT_UPDATE = "CONTENT_UPDATE"


class DetectionStatus(str, Enum):
    NEW = "NEW"
    REVIEWED = "REVIEWED"
    DISMISSED = "DISMISSED"


@dataclass
class DetectionRuleConfig:
    """
    Transparent, deterministic thresholds for change detection.
    """
    # Volume spike: current volume >= baseline * ratio AND diff >= min_diff
    volume_spike_ratio: float = 2.0
    volume_spike_min_diff: float = 3.0

    # Platform shift: absolute percentage point shift >= threshold (e.g. 0.25 = 25%)
    platform_shift_threshold: float = 0.25
    platform_shift_min_items: int = 3

    # Narrative activity: minimum current docs and multiplier over baseline
    narrative_surge_min_docs: int = 2
    narrative_surge_ratio: float = 2.0
