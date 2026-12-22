"""
OSINT Geolocation Assistance Module.
Helps analysts evaluate candidate geographic locations from textual landmarks,
signage, coordinates, and regional clues without overstating certainty.
"""

from typing import Dict, List, Any, Optional, Tuple
import re

# Gazetteer of prominent reference points and infrastructure hubs
REFERENCE_GAZETTEER = {
    "rotterdam": {"lat": 51.9244, "lon": 4.4777, "country": "Netherlands", "region": "Europe", "type": "Maritime Port"},
    "hamburg": {"lat": 53.5511, "lon": 9.9937, "country": "Germany", "region": "Europe", "type": "Maritime Port"},
    "antwerp": {"lat": 51.2194, "lon": 4.4025, "country": "Belgium", "region": "Europe", "type": "Maritime Port"},
    "strait of hormuz": {"lat": 26.5667, "lon": 56.2500, "country": "International", "region": "Middle East", "type": "Chokepoint"},
    "suez canal": {"lat": 30.7050, "lon": 32.3442, "country": "Egypt", "region": "Middle East", "type": "Canal"},
    "panama canal": {"lat": 9.0800, "lon": -79.6800, "country": "Panama", "region": "Americas", "type": "Canal / Maritime Chokepoint"},
    "balboa": {"lat": 8.9567, "lon": -79.5639, "country": "Panama", "region": "Americas", "type": "Maritime Port"},
    "colon": {"lat": 9.3598, "lon": -79.9014, "country": "Panama", "region": "Americas", "type": "Maritime Port"},
    "red sea": {"lat": 20.0000, "lon": 38.5000, "country": "International", "region": "Middle East", "type": "Maritime Corridor"},
    "black sea": {"lat": 43.4000, "lon": 34.0000, "country": "International", "region": "Europe", "type": "Maritime Sea"},
    "strait of malacca": {"lat": 4.0000, "lon": 100.0000, "country": "International", "region": "Southeast Asia", "type": "Chokepoint"},
    "bab el-mandeb": {"lat": 12.5833, "lon": 43.3333, "country": "International", "region": "Middle East", "type": "Chokepoint"},
    "houston": {"lat": 29.7604, "lon": -95.3698, "country": "United States", "region": "Americas", "type": "Maritime Port"},
    "baltic sea": {"lat": 58.0000, "lon": 20.0000, "country": "International", "region": "Europe", "type": "Sea"},
    "geneva": {"lat": 46.2044, "lon": 6.1432, "country": "Switzerland", "region": "Europe", "type": "Diplomatic Hub"},
    "brussels": {"lat": 50.8503, "lon": 4.3517, "country": "Belgium", "region": "Europe", "type": "Administrative Capital"},
    "singapore": {"lat": 1.3521, "lon": 103.8198, "country": "Singapore", "region": "Asia", "type": "Port / Financial"},
    "taipei": {"lat": 25.0330, "lon": 121.5654, "country": "Taiwan", "region": "Asia", "type": "Capital"},
}

COORDINATE_REGEX = re.compile(
    r"(?<![\d.])([-+]?\d{1,3}(?:\.\d+)?)\s*[,/ ]\s*([-+]?\d{1,3}(?:\.\d+)?)(?![\d.])"
)


def extract_coordinate_mentions(text: str) -> List[Tuple[float, float]]:
    """Extract decimal coordinates from text if present."""
    matches = COORDINATE_REGEX.findall(text)
    coords = []
    for m in matches:
        try:
            lat = float(m[0])
            lon = float(m[1])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                coords.append((lat, lon))
        except Exception:
            continue
    return coords


def analyze_geolocation_clues(
    text: str,
    metadata_coords: Optional[Tuple[float, float]] = None,
    image_clues: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Synthesize textual, coordinate, and metadata clues to generate candidate locations.
    All outputs include unresolved questions and confidence ratings.
    """
    candidates = []
    supporting_clues = []
    unresolved_questions = []

    # 1. Direct EXIF metadata coordinates
    if metadata_coords:
        lat, lon = metadata_coords
        supporting_clues.append(f"Image EXIF GPS tags contain coordinates: {lat}, {lon}")
        candidates.append({
            "name": f"EXIF Coordinate Reference ({lat:.4f}, {lon:.4f})",
            "lat": lat,
            "lon": lon,
            "confidence": "Moderate-High",
            "basis": "Extracted EXIF GPS metadata",
            "limitations": "EXIF coordinates may be spoofed, copied, or calibrated to camera position rather than subject.",
        })
    else:
        unresolved_questions.append("No EXIF GPS metadata found; location relies on secondary contextual clues.")

    # 2. Textual coordinate extraction
    found_coords = extract_coordinate_mentions(text)
    for lat, lon in found_coords:
        supporting_clues.append(f"Explicit geographic coordinates mentioned in text: {lat}, {lon}")
        candidates.append({
            "name": f"Text-Referenced Coordinate ({lat:.4f}, {lon:.4f})",
            "lat": lat,
            "lon": lon,
            "confidence": "Moderate",
            "basis": "Coordinates cited in text body",
            "limitations": "Text may describe reference points or historical locations unrelated to the event.",
        })

    # 3. Known infrastructure landmarks and gazetteer references
    text_lower = text.lower()
    for name, info in REFERENCE_GAZETTEER.items():
        if re.search(rf"\b{re.escape(name)}\b", text_lower):
            supporting_clues.append(f"Toponym / landmark match: '{name.title()}' ({info['type']})")
            candidates.append({
                "name": f"{name.title()} ({info['country']})",
                "lat": info["lat"],
                "lon": info["lon"],
                "confidence": "Moderate",
                "basis": f"Direct mention of {info['type']} in text",
                "limitations": "Mentions may be conversational or analogical rather than the physical event locus.",
            })

    # 4. Image visual clues if supplied
    if image_clues:
        for clue in image_clues:
            supporting_clues.append(f"Analyst visual observation: {clue}")
        unresolved_questions.append("Visual signage and architectural features require cross-referencing with street-level imagery.")

    if not candidates:
        unresolved_questions.append("Insufficient geographic markers or toponyms detected in provided inputs.")

    return {
        "candidate_locations": candidates,
        "supporting_clues": supporting_clues,
        "unresolved_questions": unresolved_questions,
        "analyst_guidance": "Candidate locations are research aids and must be corroborated with independent satellite or primary imagery before operational use.",
    }


def extract_geospatial_features(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Extract verified geographic coordinates and landmarks from records (documents or evidence items).
    Validates latitude and longitude within physical bounds (-90..90, -180..180).
    Preserves document and evidence provenance linkage.
    """
    geo_features = []
    seen = set()

    for rec in records:
        text = rec.get("text") or rec.get("excerpt") or ""
        doc_id = rec.get("document_id") or rec.get("id")
        ev_id = rec.get("evidence_id")
        author = rec.get("author", "unknown")
        platform = rec.get("platform", "unknown")
        ts = str(rec.get("published_at") or rec.get("timestamp") or rec.get("publication_timestamp") or "")

        # 1. Check explicit coordinates in text
        coords = extract_coordinate_mentions(text)
        for lat, lon in coords:
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                key = (doc_id, ev_id, round(lat, 4), round(lon, 4))
                if key not in seen:
                    seen.add(key)
                    geo_features.append({
                        "name": f"Coordinate ({lat:.4f}, {lon:.4f})",
                        "lat": float(lat),
                        "lon": float(lon),
                        "location_type": "Explicit Coordinate",
                        "country": "Observed Coordinates",
                        "region": "Custom",
                        "evidence_id": ev_id,
                        "document_id": doc_id,
                        "excerpt": text[:180] + ("..." if len(text) > 180 else ""),
                        "author": author,
                        "platform": platform,
                        "timestamp": ts,
                        "basis": "Explicit decimal coordinate mention in text body",
                    })

        # 2. Check gazetteer landmarks
        text_lower = text.lower()
        for name, info in REFERENCE_GAZETTEER.items():
            if re.search(rf"\b{re.escape(name)}\b", text_lower):
                lat = float(info["lat"])
                lon = float(info["lon"])
                if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                    key = (doc_id, ev_id, name)
                    if key not in seen:
                        seen.add(key)
                        geo_features.append({
                            "name": f"{name.title()} ({info['country']})",
                            "lat": lat,
                            "lon": lon,
                            "location_type": info["type"],
                            "country": info["country"],
                            "region": info["region"],
                            "evidence_id": ev_id,
                            "document_id": doc_id,
                            "excerpt": text[:180] + ("..." if len(text) > 180 else ""),
                            "author": author,
                            "platform": platform,
                            "timestamp": ts,
                            "basis": f"Toponym mention of {info['type']} in text",
                        })

    return geo_features
