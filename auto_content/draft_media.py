"""Bind a draft's opaque footage IDs to the files used by its cut plan."""

import hashlib
import os
from pathlib import Path


def media_signature(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def media_fingerprint(path, *, changed, expected_signature=None):
    before = media_signature(path)
    if expected_signature is not None and before != tuple(expected_signature):
        raise ValueError(changed)
    digest = hashlib.sha256()
    with path.open("rb") as source:
        opened = os.fstat(source.fileno())
        # Windows reports a different ctime through an open file descriptor.
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != before[:4]:
            raise ValueError(changed)
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    if media_signature(path) != before:
        raise ValueError(changed)
    return digest.hexdigest(), before


def _local_file(raw):
    path = Path(raw)
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("Choose a file stored on a local drive.")
    resolved = path.resolve(strict=True)
    if str(resolved).startswith(("\\\\", "//")) or not resolved.is_file():
        raise ValueError("Choose a file stored on a local drive.")
    return resolved


def require_footage_signatures(expected, *, changed):
    for raw, signature in expected.items():
        try:
            path = _local_file(raw)
            unchanged = path == Path(raw) and media_signature(path) == tuple(signature)
        except (OSError, ValueError):
            unchanged = False
        if not unchanged:
            raise ValueError(changed.format(name=Path(raw).name))


def capture_plan_assets(analysis, cuts, previous_assets=None):
    """Capture the catalog and hash only footage actually used in the plan."""
    previous_assets = previous_assets or {}
    sources = analysis.sources
    footage = sources["footage"]
    signatures = sources.get("footageSignatures", {})
    fingerprints = sources.get("footageFingerprints", {})
    used = {cut["file"] for cut in cuts if cut["file"] is not None}
    if not used <= signatures.keys() or not used <= footage.keys():
        raise ValueError("Generate the current cuts before saving the draft's footage.")

    assets = {}
    newly_pinned = {}
    changed = "The footage '{name}' changed after analysis. Generate the cuts again before saving the draft."
    for identifier, raw in footage.items():
        if identifier not in signatures:
            continue
        signature = tuple(signatures[identifier])
        asset = {"path": raw, "signature": signature}
        previous = previous_assets.get(identifier, {})
        previous_fingerprint = None
        if previous.get("path") == raw and tuple(previous.get("signature", ())) == signature:
            previous_fingerprint = previous.get("fingerprint")
        fingerprint = fingerprints.get(identifier) or previous_fingerprint
        if identifier in used and not fingerprint:
            require_footage_signatures({raw: signature}, changed=changed)
            message = changed.format(name=Path(raw).name)
            try:
                fingerprint, _ = media_fingerprint(Path(raw), changed=message, expected_signature=signature)
            except OSError as error:
                raise ValueError(message) from error
            newly_pinned[raw] = signature
        if fingerprint:
            asset["fingerprint"] = fingerprint
        assets[identifier] = asset

    require_footage_signatures(newly_pinned, changed=changed)
    return assets


def _matching_original(asset, *, verify_hash):
    try:
        path = _local_file(asset["path"])
        signature = media_signature(path)
        expected = tuple(asset["signature"])
        if signature != expected:
            fingerprint = asset.get("fingerprint")
            if not verify_hash or not fingerprint or signature[2] != expected[2]:
                return None
            actual, signature = media_fingerprint(path, changed="The replacement footage changed while it was read.",
                                                  expected_signature=signature)
            if actual != fingerprint:
                return None
    except (OSError, ValueError):
        return None
    return {**asset, "path": str(path), "signature": signature}


def restore_plan_assets(assets, cuts, candidates=()):
    """Resolve used media by file identity or exact content and retain available unused items."""
    used = {cut["file"] for cut in cuts if cut["file"] is not None}
    if not used <= assets.keys():
        raise ValueError("The draft is missing a footage reference. Reopen its original footage before continuing.")
    resolved = {}
    missing = {}
    for identifier, asset in assets.items():
        match = _matching_original(asset, verify_hash=identifier in used)
        if match is not None:
            resolved[identifier] = match
        elif identifier in used:
            missing.setdefault((asset["signature"][2], asset.get("fingerprint")), []).append(identifier)

    missing = {key: identifiers for key, identifiers in missing.items() if key[1]}
    sizes = {size for size, _ in missing}
    for raw in candidates:
        if not missing:
            break
        try:
            path = _local_file(raw)
            signature = media_signature(path)
            if signature[2] not in sizes:
                continue
            fingerprint, signature = media_fingerprint(path, changed="The replacement footage changed while it was read.",
                                                         expected_signature=signature)
        except (OSError, ValueError):
            continue
        for identifier in missing.pop((signature[2], fingerprint), ()):
            resolved[identifier] = {"path": str(path), "signature": signature, "fingerprint": fingerprint}

    unavailable = next((identifier for identifier in assets if identifier in used and identifier not in resolved), None)
    if unavailable is not None:
        name = Path(assets[unavailable]["path"]).name
        raise ValueError(f"Draft footage '{name}' is missing or changed. Relink a copy of the original clip.")
    return resolved
