from __future__ import annotations

import hashlib
import json
from inspect import signature

from taskledger.api import sync


def test_sync_api_signatures_match_the_wrapper_baseline() -> None:
    signatures = {name: str(signature(getattr(sync, name))) for name in sync.__all__}
    encoded = json.dumps(signatures, sort_keys=True).encode()
    assert hashlib.sha256(encoded).hexdigest() == (
        "7f7d928c34391eb52dc94b877914522edf687ad125c018560c79bca42f967bbd"
    )
