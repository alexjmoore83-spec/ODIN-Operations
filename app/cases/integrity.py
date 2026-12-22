"""
Cryptographic Integrity Verification Engine for Case Bundles.
Implements SHA-256 file hashing, deterministic root hash calculation, and tamper verification.

NOTE ON CRYPTOGRAPHIC CLAIMS:
SHA-256 integrity verification provides tamper detection and bit-level integrity validation.
It does NOT constitute cryptographic authenticity or digital identity provenance.
"""

import hashlib
from typing import Dict, Any, Tuple

from app.cases.bundle import DATA_FILES, ALL_BUNDLE_FILES
from app.cases.exceptions import (
    IntegrityVerificationError,
    TamperDetectedError,
    SecurityValidationError,
)


def compute_sha256_bytes(data: bytes) -> str:
    """Compute SHA-256 hexadecimal digest for raw bytes."""
    h = hashlib.sha256()
    h.update(data)
    return h.hexdigest()


def compute_deterministic_root_hash(file_hashes: Dict[str, str]) -> str:
    """
    Compute deterministic root hash across substantive DATA_FILES.
    
    Process:
    1. Filter to substantive files in DATA_FILES.
    2. Sort filenames lexicographically.
    3. Construct canonical representation: 'filename:sha256\n' per entry.
    4. Compute SHA-256 of the canonical representation.
    
    Excludes manifest.json and integrity.json to ensure that volatile metadata
    such as export timestamps does not alter content-derived root hash determinism.
    """
    lines = []
    for filename in sorted(DATA_FILES):
        if filename in file_hashes:
            lines.append(f"{filename}:{file_hashes[filename]}")
    canonical_repr = "\n".join(lines) + ("\n" if lines else "")
    return compute_sha256_bytes(canonical_repr.encode("utf-8"))


def build_integrity_manifest(file_bytes_map: Dict[str, bytes]) -> Tuple[Dict[str, str], str]:
    """
    Calculate individual SHA-256 digests and deterministic root hash from a file bytes dictionary.
    Returns: (file_hashes_map, root_hash)
    """
    file_hashes: Dict[str, str] = {}
    for filename, raw_bytes in file_bytes_map.items():
        file_hashes[filename] = compute_sha256_bytes(raw_bytes)

    root_hash = compute_deterministic_root_hash(file_hashes)
    return file_hashes, root_hash


def verify_bundle_integrity(
    file_bytes_map: Dict[str, bytes],
    manifest: Dict[str, Any],
    integrity_doc: Dict[str, Any],
) -> None:
    """
    Strictly verify the cryptographic integrity of an extracted bundle.
    
    Validations:
    1. Rejects missing required data files.
    2. Rejects unexpected files outside ALL_BUNDLE_FILES.
    3. Recomputes SHA-256 for every file and compares with integrity.json and manifest.json.
    4. Recomputes root hash and compares with integrity.json and manifest.json.
    
    Raises TamperDetectedError or SecurityValidationError upon any discrepancy.
    """
    # 1. Unexpected files check
    for fname in file_bytes_map.keys():
        if fname not in ALL_BUNDLE_FILES:
            raise SecurityValidationError(
                f"Bundle contains unexpected or unauthorized member: '{fname}'"
            )

    # 2. Required files check
    declared_files = manifest.get("files", [])
    for required_file in DATA_FILES:
        if required_file not in file_bytes_map:
            raise TamperDetectedError(
                f"Bundle is missing required case component: '{required_file}'"
            )
        if required_file not in declared_files:
            raise TamperDetectedError(
                f"Required component '{required_file}' omitted from manifest file list."
            )

    # 3. Individual file hash verification
    declared_integrity_hashes = integrity_doc.get("files", {})
    manifest_hashes = manifest.get("file_hashes", {})

    computed_hashes: Dict[str, str] = {}
    for filename, content_bytes in file_bytes_map.items():
        actual_hash = compute_sha256_bytes(content_bytes)
        computed_hashes[filename] = actual_hash

        # Verify against integrity.json if it is a data file
        if filename in DATA_FILES:
            expected_integrity_hash = declared_integrity_hashes.get(filename)
            if not expected_integrity_hash:
                raise TamperDetectedError(
                    f"Integrity metadata missing hash for substantive file: '{filename}'"
                )
            if actual_hash != expected_integrity_hash:
                raise TamperDetectedError(
                    f"Integrity check failed for '{filename}': "
                    f"expected {expected_integrity_hash}, computed {actual_hash}. File has been tampered with."
                )

            expected_manifest_hash = manifest_hashes.get(filename)
            if expected_manifest_hash and actual_hash != expected_manifest_hash:
                raise TamperDetectedError(
                    f"Manifest hash mismatch for '{filename}': "
                    f"expected {expected_manifest_hash}, computed {actual_hash}."
                )

    # 4. Deterministic Root Hash verification
    recomputed_root = compute_deterministic_root_hash(computed_hashes)
    expected_integrity_root = integrity_doc.get("root_hash")
    expected_manifest_root = manifest.get("root_hash")

    if not expected_integrity_root:
        raise TamperDetectedError("Missing 'root_hash' in integrity.json.")
    if recomputed_root != expected_integrity_root:
        raise TamperDetectedError(
            f"Cryptographic root hash mismatch: expected {expected_integrity_root}, "
            f"recomputed {recomputed_root}. Bundle contents have been altered."
        )

    if expected_manifest_root and recomputed_root != expected_manifest_root:
        raise TamperDetectedError(
            f"Manifest root hash mismatch: expected {expected_manifest_root}, "
            f"recomputed {recomputed_root}."
        )
