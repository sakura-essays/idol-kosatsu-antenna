"""Bounded article rechecks and gradual historical releases."""
import collections
import datetime as dt
import re
from urllib.error import HTTPError

from article_page import Page
from autopublication import VERSION, current, timestamp
from catalog import norm, valid_date
from feed import canonical
from network import Deferred, RobotsDenied
from people import SUBJECT_RULE

DAY = dt.timedelta(days=1)
TRANSIENT_CODES = {408, 425, 429, 500, 502, 503, 504}


def check_page(article, classifier, network, fingerprint, history=()):
    data, _ = network.get(article['url'])
    page = Page(article['url'], data, exclude_quotations=True)
    body, published, tags = page.article()
    page_url = page.metadata.get('canonical') or page.metadata.get('og:url')
    if page_url and canonical(page_url) != article['url']:
        raise ValueError('canonical article mismatch')
    if not body:
        raise ValueError('public article body unavailable')
    ev = classifier.assess(article['title'], body, tags, history, origin='page', truncated=not page.available)
    ev['taxonomy_hash'] = fingerprint
    if article.get('origin') == 'person':
        from person_articles import RULE_VERSION
        ev['person_rule'] = RULE_VERSION
    return ev, published, page


def due(article, fingerprint, now):
    state = article.get('retry', {})
    if state.get('version') != VERSION or state.get('taxonomy_hash') != fingerprint:
        return True
    resume = timestamp(state.get('next'))
    # A closed record remains recoverable on source update or a new rule/dictionary.
    # Closed records are scheduled for a low-frequency retry, not permanently excluded.
    if state.get('closed'):
        last = timestamp(state.get('last'))
        return last is None or now-last >= DAY*30
    return resume is None or resume <= now


def outcome(article, status, fingerprint, now):
    state = article.get('retry', {})
    if state.get('version') != VERSION or state.get('taxonomy_hash') != fingerprint:
        state = {}
    first = timestamp(state.get('first')) or now
    attempts = state.get('attempts', 0) + 1
    state = {'version': VERSION, 'taxonomy_hash': fingerprint, 'first': first.isoformat(),
             'attempts': attempts, 'last': now.isoformat(), 'cause': status, 'person_subject_rule': SUBJECT_RULE}
    if status == 'source_not_public':
        state['closed'] = 'source_not_public'
    elif now - first >= DAY * (21 if status == 'temporary_access_failure' else 7) or attempts >= (7 if status == 'temporary_access_failure' else 4):
        state['closed'] = 'recheck_exhausted:' + status
    else:
        wait = dt.timedelta(days=min(3, 2 ** (attempts - 1)))
        state['next'] = min(now + wait, first + (21 if status == 'temporary_access_failure' else 7) * DAY).isoformat()
    article['retry'] = state


def recheck(article, classifier, network, fingerprint, now, history=()):
    try:
        ev, published, page = check_page(article, classifier, network, fingerprint, history)
        article['page_evidence'] = ev
        if not valid_date(article.get('published_at')) and valid_date(published):
            article['published_at'] = published
        if ev['result'] == 'pending' or not valid_date(article.get('published_at')):
            outcome(article, ev['reason'] if valid_date(article.get('published_at')) else 'publication_date_unverified', fingerprint, now)
        else:
            article.pop('retry', None)
        return page
    except Deferred:
        return None
    except RobotsDenied:
        outcome(article, 'robots_disallowed', fingerprint, now)
    except HTTPError as exc:
        reason = 'temporary_access_failure' if exc.code in TRANSIENT_CODES else 'source_not_public' if exc.code in (404, 410) else 'page_access_unavailable'
        outcome(article, reason, fingerprint, now)
    except (OSError, TimeoutError):
        outcome(article, 'temporary_access_failure', fingerprint, now)
    except ValueError:
        outcome(article, 'public_body_unavailable', fingerprint, now)
    return None


def archive_daily_budget(settings, now):
    budget = settings.get('archive_daily_limit', 140)
    boost = settings.get('archive_release_boost', {})
    if boost.get('date') == now.date().isoformat():
        budget += boost.get('additional_slots', 0)
    return budget


def release_archives(records, now, daily_limit=140, author_limit=5, *, archive_limit=None):
    today = now.date().isoformat()
    released_today = [a for a in records.values() if a.get('archive_released_on') == today]
    counts = collections.Counter(a['author_id'] for a in released_today)
    remaining = max(0, daily_limit - len(released_today))
    pending = sorted((a for a in records.values() if a['status'] == 'archive' and not a.get('archive_released_on')),
                     key=lambda a: timestamp(a['published_at']), reverse=True)
    public = [a for a in records.values() if a['status'] == 'published']
    groups = collections.Counter(g for a in public for g in a.get('group_ids', ()))
    writers = collections.Counter(a['author_id'] for a in public)
    titles = {(a['author_id'], a['published_at'][:10], norm(a['title']))
              for a in public if a.get('title') and a.get('published_at')}
    bodies = {(a['author_id'], value) for a in public
              if (value := a.get('page_evidence', {}).get('body_hash'))}

    def coverage_priority(article):
        article_groups = article.get('group_ids', ())
        # An incidental mention of a small group should not lift a heavily
        # covered group to the front of the queue.
        group_count = max((groups[g] for g in article_groups), default=100)
        era = 0 if article['published_at'] < '2010' else 1 if article['published_at'] < '2020' else 2
        music = bool(article.get('song_ids')) or bool(re.search(
            r'歌詞|編曲|作曲|歌唱|声質|振付|振り付け|アルバム|楽曲|カップリング|MV',
            article.get('title', ''), re.I))
        return (group_count >= 40, era, not music, group_count, writers[article['author_id']])

    def distribute(candidates, slots):
        by_author = collections.defaultdict(collections.deque)
        candidates = sorted(candidates, key=coverage_priority)
        if candidates and all(a.get('origin') == 'author-archive' for a in candidates):
            candidates.sort(key=lambda a: a.get('page_evidence', {}).get('person_focus', {}).get('label') != 'A')
        for article in candidates:
            by_author[article['author_id']].append(article)
        authors = sorted(by_author, key=lambda key: counts[key])
        initial = slots
        for _ in range(author_limit):
            for author in authors:
                if not slots:
                    return initial
                bucket = by_author[author]
                if counts[author] >= author_limit:
                    continue
                while bucket:
                    article = bucket.popleft()
                    title = (author, article['published_at'][:10], norm(article['title'])) if article.get('title') else None
                    body = article.get('page_evidence', {}).get('body_hash')
                    if title in titles or (body and (author, body) in bodies):
                        continue
                    if title:
                        titles.add(title)
                    if body:
                        bodies.add((author, body))
                    article['archive_released_on'] = today
                    counts[author] += 1
                    slots -= 1
                    break
        return initial - slots

    if archive_limit is None:
        return distribute(pending, remaining)
    used_archive = sum(a.get('origin') == 'author-archive' for a in released_today)
    regular_remaining = max(0, daily_limit - (len(released_today) - used_archive))
    archive_remaining = max(0, archive_limit - used_archive)
    regular = (a for a in pending if a.get('origin') != 'author-archive')
    archive = (a for a in pending if a.get('origin') == 'author-archive')
    return distribute(regular, regular_remaining) + distribute(archive, archive_remaining)
