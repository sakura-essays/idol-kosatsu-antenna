"""Bounded scheduled link verification, retaining articles between transient failures."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

from person_pages import publication_key, digest


def verify_links(root, articles, read, write, safe_url, agent):
    path = root / 'state/person-link-checks.json'
    checked = read(path, {})
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_EVENT_NAME') != 'schedule':
        return {key for key, record in checked.items() if record.get('missing')}
    now = datetime.now(timezone.utc)
    seen = {}
    for article in articles:
        url = publication_key(article['url'])
        seen.setdefault(digest(url), url)
    checked = {key: record for key, record in checked.items() if key in seen}
    queues = defaultdict(list)
    total = 0
    def priority(key):
        prior = checked.get(key, {})
        return prior.get('failures') != 1, prior.get('checked', ''), key

    for key in sorted(seen, key=priority):
        url = seen[key]
        parts = urlsplit(url)
        if parts.scheme != 'https' or not parts.hostname or parts.port not in (None, 443):
            continue
        prior = checked.get(key, {})
        if prior and now - datetime.fromisoformat(prior['checked']) < timedelta(days=1):
            continue
        if len(queues[parts.hostname]) < 4:
            queues[parts.hostname].append((key, url))
            total += 1
        if total >= 20:
            break
    queues = {host: entries for host, entries in queues.items() if entries}

    def check_host(item):
        host, entries = item
        robots_url = f'https://{host}/robots.txt'
        headers = {'User-Agent': agent}
        robots = RobotFileParser(robots_url)

        class SiteRedirect(HTTPRedirectHandler):
            max_redirections = 3

            def redirect_request(self, req, fp, code, msg, response_headers, target):
                safe_url(target)
                if urlsplit(target).hostname != host:
                    raise ValueError('Article moved to another host')
                if not req.full_url.endswith('/robots.txt') and not robots.can_fetch(agent, target):
                    raise ValueError('Redirect target is disallowed')
                redirect = super().redirect_request(req, fp, code, msg, response_headers, target)
                if redirect and req.get_method() == 'HEAD':
                    redirect.method = 'HEAD'
                return redirect

        opener = build_opener(SiteRedirect())
        try:
            safe_url(robots_url)
            with opener.open(Request(robots_url, headers=headers), timeout=3) as response:
                robots.parse(response.read(512_000).decode('utf-8', errors='replace').splitlines())
        except HTTPError as error:
            if error.code not in (404, 410):
                return [(key, None) for key, _ in entries]
            robots.parse([])
        except (URLError, OSError, ValueError):
            return [(key, None) for key, _ in entries]
        result = []
        for key, url in entries:
            outcome = None
            try:
                safe_url(url)
                if robots.can_fetch(agent, url):
                    # A ranged GET avoids false 404s on servers implementing HEAD differently.
                    request = Request(url, headers={**headers, 'Range': 'bytes=0-0'})
                    with opener.open(request, timeout=3) as response:
                        outcome = False if response.status in (200, 206) else None
            except HTTPError as error:
                if error.code in (404, 410):
                    outcome = True
            except (URLError, OSError, ValueError):
                pass
            result.append((key, outcome))
        return result

    with ThreadPoolExecutor(max_workers=6) as pool:
        for batch in pool.map(check_host, queues.items()):
            for key, missing in batch:
                prior = checked.get(key, {})
                count = prior.get('failures', 0)
                if missing is not None:
                    count = count + 1 if missing else 0
                checked[key] = {'checked': now.isoformat(), 'failures': count, 'missing': count >= 2}
    write(path, checked)
    return {key for key, record in checked.items() if record['missing']}
