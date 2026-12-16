/* Shared, DOM-free search and fair discovery. */
(function(root){
const norm=s=>String(s||'').normalize('NFKC').toLocaleLowerCase('ja').replace(/\s+/g,' ').trim();
function day(value){if(/^\d{4}-\d{2}-\d{2}$/.test(value))return value;const millis=Date.parse(value);return Number.isFinite(millis)?new Date(millis+9*3600000).toISOString().slice(0,10):''}
function shuffle(rows,rng=Math.random){const a=[...rows];for(let i=a.length-1;i>0;i--){const j=Math.floor(rng()*(i+1));[a[i],a[j]]=[a[j],a[i]]}return a}
function balanced(rows){const buckets=new Map();for(const a of rows){if(!buckets.has(a.author_id))buckets.set(a.author_id,[]);buckets.get(a.author_id).push(a)}let active=[...buckets.values()];const out=[];let index=0;while(active.length){const next=[];for(const a of active){out.push(a[index]);if(a.length>index+1)next.push(a)}active=next;index++}return out}
function articleScopes(article, groups, design, people = new Map()){
  const subjects = article.group_ids.length ? article.group_ids : (article.person_ids || [])
    .flatMap(id => Object.keys(people.get(id)?.groups || {}));
  const scopes = new Set(subjects.map(id =>
    design.group_scopes[id] || design.category_scopes[groups.get(id)?.category_id]).filter(Boolean));
  const mixed = scopes.delete('mixed');
  if (mixed) {
    scopes.add('women');
    scopes.add('men');
  }
  if (!article.group_ids.length) {
    for (const id of article.category_ids) {
      const scope = design.category_scopes[id];
      if (scope) scopes.add(scope);
    }
  }
  if (article.group_ids.length > 1 || scopes.size > 1 || article.category_ids.includes('culture')) scopes.add('cross');
  return scopes;
}
const personKey = value => norm(value).replace(/[\s\u200b]+/g, '');
function personLookup(people) {
  const names = new Map();
  const scoped = new Map();
  const subjectOnly = new Set();
  const add = (index, key, id) => {
    if (!index.has(key)) index.set(key, new Set());
    index.get(key).add(id);
  };
  for (const row of people) {
    for (const value of [row.name, row.reading, ...(row.aliases || []), ...(row.nicknames || [])]) {
      const key = personKey(value);
      if (key.length < 2) continue;
      add(names, key, row.id);
      for (const group of Object.keys(row.groups || {})) add(scoped, group + '\0' + key, row.id);
    }
    for (const [group, nicknames] of Object.entries(row.group_nicknames || {}))
      for (const value of nicknames) add(scoped, group + '\0' + personKey(value), row.id);
    if (row.subject_search_only) subjectOnly.add(row.id);
  }
  return { names, scoped, subjectOnly };
}
function personQuery(query, index, groups = [], group = '') {
  if (!index) return [];
  const parts = query.split(/\s+/);
  let explicitGroup = false;
  if (parts.length > 1) {
    const explicit = groups.find(row => [row.name, ...(row.aliases || [])]
      .some(name => norm(name) === parts[0]));
    if (explicit) {
      group = explicit.id;
      explicitGroup = true;
      query = parts.slice(1).join(' ');
    }
  }
  const resolve = value => {
    const key = personKey(value);
    const scoped = group && index.scoped.get(group + '\0' + key);
    const ids = scoped || (!explicitGroup && index.names.get(key));
    return ids?.size === 1 ? [...ids][0] : '';
  };
  const single = resolve(query);
  if (single) return [single];
  const list = query.split(/[、,/／]+/);
  const terms = (list.length > 1 ? list : query.split(/\s+(?:と\s+)?/)).filter(Boolean);
  const ids = terms.map(resolve);
  return ids.length > 1 && ids.every(Boolean) ? [...new Set(ids)] : [];
}
function filter(rows, filters, groups = [], members = [], categories = [], people) {
  const { q, category, group, topic, era, author, scope, person, source_kind } = filters;
  const query = norm(q);
  const terms = query.split(' ').filter(Boolean);
  const matches = item => [item.name, ...(item.aliases || [])].some(alias => norm(alias) === query);
  const family = query && categories.find(matches);
  const exact = family ? [] : groups.filter(matches).map(group => group.id);
  const legacy = exact.length && members
    .filter(m => [m.name, ...(m.aliases || [])].some(alias => norm(alias) === query))
    .map(m => m.id);
  const queried = family ? [] : personQuery(query, people, groups, group);
  const required = person ? [...new Set([person, ...queried])] : queried.length > 1 ? queried : [];
  const keywordMatch = a => queried.length !== 1 || a.person_ids?.includes(queried[0]) ||
    (!people?.subjectOnly.has(queried[0]) && a.member_ids?.includes(queried[0])) ||
    Boolean(exact.length && a.group_ids.some(id => exact.includes(id)));
  return rows.filter(a =>
    (!exact.length || a.group_ids.some(id => exact.includes(id)) ||
      (legacy.length && a.member_ids?.some(id => legacy.includes(id))) ||
      (queried.length && queried.every(id => a.person_ids?.includes(id)))) &&
    (family ? a.category_ids.includes(family.id) : queried.length > 0 || terms.every(term => a.search.includes(term))) &&
    keywordMatch(a) &&
    required.every(id => a.person_ids?.includes(id)) &&
    (!category || a.category_ids.includes(category)) &&
    (!group || a.group_ids.includes(group)) &&
    (!topic || a.topic_ids.includes(topic)) &&
    (!source_kind || (a.source_kind || 'personal') === source_kind) &&
    (!era || (a.era ?? Math.floor(Number(day(a.published_at).slice(0, 4)) / 10) * 10) === Number(era)) &&
    (!author || a.author_id === author) &&
    (!scope || a.scopes?.has(scope)));
}
function draw(rows,rng=Math.random){const ids=[...new Set(rows.map(a=>a.author_id))];if(!ids.length)return null;const id=ids[Math.floor(rng()*ids.length)];const own=rows.filter(a=>a.author_id===id);return own[Math.floor(rng()*own.length)]}
const api={norm,day,shuffle,balanced,articleScopes,filter,draw,personKey,personLookup,personQuery};root.AntennaCore=api;if(typeof module!=='undefined')module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
