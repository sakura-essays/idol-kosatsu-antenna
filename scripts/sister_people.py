"""Read the specialist's published coverage for cross-site canonical selection."""
import json
import os
from urllib.error import URLError
from urllib.request import Request, urlopen

from person_pages import ID, SAKAMICHI

LIMIT = 4_000_000


def published_coverage(root, read, write):
    # CI preview builds remain offline. An ordinary local build uses its last known snapshot.
    cache = root / 'state/sister-person-coverage.json'
    previous = read(cache, {})
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_REF') != 'refs/heads/main':
        return previous
    try:
        request = Request(SAKAMICHI + '/people/coverage.json', headers={'Accept': 'application/json'})
        with urlopen(request, timeout=8) as response:
            if response.geturl() != request.full_url:
                raise ValueError('Unexpected sister manifest URL')
            raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError('Coverage manifest exceeds size limit')
        current = json.loads(raw)
        if not isinstance(current, dict) or any(
            not ID.fullmatch(ident) or not isinstance(row, dict)
            or not isinstance(row.get('identity'), str)
            or not isinstance(row.get('eligible'), bool)
            or not isinstance(row.get('articles'), list)
            or not all(isinstance(key, str) and len(key) == 24 for key in row['articles'])
            for ident, row in current.items()
        ):
            raise ValueError('Invalid sister coverage')
    except (URLError, OSError, ValueError) as exc:
        print('Sister coverage unavailable. Reusing last verified snapshot:', exc)
        return previous
    if current != previous:
        write(cache, current)
    return current
