'use strict';
(() => {
  const normalize = value => value.normalize('NFKC').toLowerCase().replaceAll('山崎天', '山﨑天');
  const matches = (query, text) => normalize(query).trim().split(/\s+/)
    .every(term => normalize(text).includes(term));
  const directory = document.getElementById('person-directory-search');
  if (directory) {
    const entries = [...document.querySelectorAll('[data-person-search]')];
    const count = document.getElementById('person-directory-count');
    function updateDirectory() {
      let visible = 0;
      for (const entry of entries) {
        entry.hidden = !matches(directory.value, entry.dataset.personSearch);
        if (!entry.hidden) visible++;
      }
      count.textContent = visible + '人';
    }
    directory.closest('label').hidden = false;
    count.hidden = false;
    directory.addEventListener('input', updateDirectory);
    updateDirectory();
  }

  const analytics = window.AntennaAnalytics;
  if (document.body.dataset.personView === 'person_page') {
    // The common analytics script handles article clicks and impressions once.
    const list = document.getElementById('person-articles');
    const search = document.getElementById('person-search');
    if (search) {
      const sort = document.getElementById('person-sort');
      const topic = document.getElementById('person-topic');
      const writer = document.getElementById('person-writer');
      const count = document.getElementById('person-result-count');
      const rows = [...list.querySelectorAll('.person-entry')].map(node => ({
        node, writer: node.dataset.writer, topics: JSON.parse(node.dataset.topics),
        text: node.textContent, date: Date.parse(node.dataset.date),
      }));
      function showRows() {
        let visible = 0;
        for (const row of rows) {
          row.node.hidden = !((!writer.value || row.writer === writer.value)
            && (!topic.value || row.topics.includes(topic.value))
            && matches(search.value, row.text));
          if (!row.node.hidden) visible++;
        }
        count.textContent = visible ? visible + '本' : '条件に合う記事はありません。';
        document.body.dataset.personResults = String(visible);
        document.body.dataset.personSort = sort.value;
        document.body.dataset.personTopic = topic.value;
        document.body.dataset.personSearchActive = String(Boolean(search.value.trim()));
        return visible;
      }
      function filter(kind) {
        showRows();
        analytics?.track('filter_change', { filter_kind: kind, filter_author: writer.value || 'all' });
      }
      let debounce;
      search.addEventListener('input', () => {
        showRows();
        clearTimeout(debounce);
        debounce = setTimeout(() => filter('search'), 450);
      });
      sort.addEventListener('change', () => {
        const ordered = sort.value === 'new' ? rows : [...rows].sort((a, b) =>
          (Number.isFinite(a.date) ? a.date : Infinity) - (Number.isFinite(b.date) ? b.date : Infinity));
        const fragment = document.createDocumentFragment();
        for (const row of ordered) fragment.append(row.node);
        list.append(fragment);
        filter('sort');
        analytics?.observe();
      });
      topic.addEventListener('change', () => filter('topic'));
      writer.addEventListener('change', () => filter('author'));
      search.closest('.person-filters').hidden = false;
      count.hidden = false;
      showRows();
    }
  }

  function trackNavigation(event) {
    if (event.type === 'auxclick' ? event.button !== 1 : event.button > 0) return;
    const link = event.target.closest?.('[data-person-nav]');
    if (!link) return;
    analytics?.track('person_navigation', {
      destination: link.dataset.personNav,
      target_person_id: link.dataset.targetPersonId || '',
      target_group_id: link.dataset.groupId || '',
    });
  }
  document.addEventListener('click', trackNavigation);
  document.addEventListener('auxclick', trackNavigation);
})();
