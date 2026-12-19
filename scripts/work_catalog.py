"""Group-scoped work metadata for archive triage and public search."""
import collections
import re

from catalog import match, norm
from feed import canonical

QUOTED = re.compile(r'「([^」]+)」|『([^』]+)』|“([^”]+)”')


class WorkCatalog:
    def __init__(self, rows, taxonomy):
        self.rows = rows
        self.groups = collections.defaultdict(list)
        self.reviewed = collections.defaultdict(list)
        group_ids = {row['id'] for row in taxonomy['groups']}
        work_groups = {row['group_id'] for row in rows}
        self.group_names = {
            group['id']: (group['name'], *group.get('aliases', ()))
            for group in taxonomy['groups'] if group['id'] in work_groups
        }
        self.historical = {group['id'] for group in taxonomy['groups']
                           if group.get('archive_only') and group.get('search_only')}
        ids = {row['id'] for row in taxonomy['songs']}
        for row in rows:
            if row['id'] in ids or row['group_id'] not in group_ids:
                raise ValueError(f"Invalid work identifier: {row['id']}")
            ids.add(row['id'])
            terms = tuple(norm(value) for value in (row['name'], *row.get('aliases', ())))
            self.groups[row['group_id']].append((row, terms))
            for url in row.get('reviewed_articles', ()):
                self.reviewed[canonical(url)].append(row)

    def for_title(self, title, group_ids):
        quoted = {norm(next(value for value in fragment if value)) for fragment in QUOTED.findall(title)}
        result = {}
        for ident in group_ids:
            for work, terms in self.groups.get(ident, ()):
                if quoted.intersection(terms) or (
                    not work.get('quoted_only') and any(match(term, title) for term in terms)
                ):
                    for term in terms:
                        result.setdefault(term, set()).add(work['id'])
        # If a comparison mentions two groups with the same work name, the
        # headline alone cannot disambiguate that association.
        ambiguous = set().union(*(ids for ids in result.values() if len(ids) > 1))
        return sorted(set().union(*result.values()) - ambiguous)

    def for_article(self, article):
        groups = article['group_ids']
        reviewed = {row['id'] for row in self.reviewed.get(article['url'], ()) if row['group_id'] in groups}
        return reviewed.union(self.for_title(article['title'], groups))

    def title_candidates(self, title, source_groups=()):
        named = {ident for ident, names in self.group_names.items()
                 if any(match(name, title) for name in names)}
        return self.for_title(title, named or source_groups)

    def archive_subjects(self, title, body, current_groups):
        """Require both an identified performer and a catalogued work."""
        lead = title + '\n' + body[:600]
        groups = {
            ident for ident in self.historical.intersection(self.group_names)
            if any(match(name, title if current_groups else lead) for name in self.group_names[ident])
            and self.for_title(lead, (ident,))
        }
        return groups if len(groups) == 1 else set()
