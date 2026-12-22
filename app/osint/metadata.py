"""
OSINT Metadata Extraction Module.
Extracts file system and image EXIF metadata, GPS coordinates, device information,
and reports stripped/absent metadata status.
"""

from pathlib import Path
from typing import Dict, Any, Optional
from datetime import datetime, timezone
from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS

from app.core.logging import get_logger

logger = get_logger("osint.metadata")


def _convert_to_degrees(value) -> float:
    """Helper function to convert GPS coordinates stored in EXIF to degrees in float."""
    try:
        d = float(value[0])
        m = float(value[1])
        s = float(value[2])
        return d + (m / 60.0) + (s / 3600.0)
    except Exception:
        return 0.0


def extract_file_metadata(file_path: Path | str) -> Dict[str, Any]:
    """
    Extract comprehensive metadata from a user-provided file.
    Works for arbitrary files and provides deep EXIF inspection for images.
    """
    path = Path(file_path)
    if not path.exists():
        return {"error": f"File does not exist: {path}"}

    stat = path.stat()
    created_ts = datetime.fromtimestamp(stat.st_ctime, tz=timezone.utc).isoformat()
    modified_ts = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()

    result = {
        "filename": path.name,
        "extension": path.suffix.lower(),
        "size_bytes": stat.st_size,
        "created_timestamp": created_ts,
        "modified_timestamp": modified_ts,
        "exif_present": False,
        "gps_present": False,
        "camera_make": None,
        "camera_model": None,
        "software": None,
        "gps_latitude": None,
        "gps_longitude": None,
        "raw_exif": {},
        "analyst_note": "Metadata provides technical provenance clues but does not definitively establish authenticity.",
    }

    # Inspect EXIF if image
    if path.suffix.lower() in [".jpg", ".jpeg", ".png", ".tiff", ".webp"]:
        try:
            with Image.open(path) as img:
                exif_data = img._getexif()
                if exif_data:
                    result["exif_present"] = True
                    gps_info = {}

                    for tag_id, value in exif_data.items():
                        tag_name = TAGS.get(tag_id, tag_id)
                        if tag_name == "Make":
                            result["camera_make"] = str(value)
                        elif tag_name == "Model":
                            result["camera_model"] = str(value)
                        elif tag_name == "Software":
                            result["software"] = str(value)
                        elif tag_name == "GPSInfo":
                            for gps_tag_id in value:
                                sub_tag = GPSTAGS.get(gps_tag_id, gps_tag_id)
                                gps_info[sub_tag] = value[gps_tag_id]

                        # Store serializable string representation
                        if not isinstance(value, bytes):
                            result["raw_exif"][str(tag_name)] = str(value)

                    if gps_info:
                        result["gps_present"] = True
                        lat = gps_info.get("GPSLatitude")
                        lat_ref = gps_info.get("GPSLatitudeRef", "N")
                        lon = gps_info.get("GPSLongitude")
                        lon_ref = gps_info.get("GPSLongitudeRef", "E")

                        if lat and lon:
                            lat_deg = _convert_to_degrees(lat)
                            if lat_ref != "N":
                                lat_deg = -lat_deg
                            lon_deg = _convert_to_degrees(lon)
                            if lon_ref != "E":
                                lon_deg = -lon_deg

                            result["gps_latitude"] = round(lat_deg, 6)
                            result["gps_longitude"] = round(lon_deg, 6)
        except Exception as e:
            logger.debug(f"Could not read EXIF data from {path}: {e}")

    if not result["exif_present"]:
        result["metadata_status"] = "No EXIF metadata found (metadata may have been stripped by social platform or upload tool)."
    else:
        result["metadata_status"] = "EXIF metadata populated."

    return result
