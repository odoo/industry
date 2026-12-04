import hashlib
import json


def fingerprint(operation, payload):
    """Compare complete API revisions, retaining meaningful zero/false values."""
    value = json.dumps([operation, payload], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(value.encode()).hexdigest()
