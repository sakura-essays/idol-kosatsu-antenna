'use strict';
const D=window.ANTENNA,C=window.AntennaCore,$=id=>document.getElementById(id);
const maps={};for(const k of ['groups','categories','members','songs','topics'])maps[k]=new Map(D.taxonomy[k].map(x=>[x.id,x]));
const writers=new Map(D.authors.map(x=>[x.id,x]));
const params = new URLSearchParams(location.search);
const people = new Map((D.people || []).map(row => [row.id, row]));
const personNames = C.personLookup(people.values());
const peopleCollator = new Intl.Collator('ja');
const peopleOrder = [...people.values()].sort((a, b) =>
  peopleCollator.compare(a.reading || a.name, b.reading || b.name));
let selectedPerson = people.has(params.get('person')) ? params.get('person') : '';
const localAuthor = Boolean(D.authorArticles && (!writers.has(params.get('author')) || params.get('author') === window.PRESET_AUTHOR));
if (localAuthor) D.articles = D.unpack(D.authorArticles);
let archiveReady = localAuthor || !D.parts.length;
const escape=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const names=(ids,k)=>ids.map(id=>maps[k].get(id)?.name||id);
const design = D.visual;
const scopeLabels = new Map([['', 'すべて'], ['women', '女性アイドル'], ['men', '男性アイドル'], ['cross', '横断・業界']]);
const publisherNames = {note:'note', hatena:'はてなブログ', ameba:'Ameba'};
const searchFields = {
  group_ids: maps.groups, member_ids: maps.members, song_ids: maps.songs,
  category_ids: maps.categories, topic_ids: maps.topics, person_ids: people,
};
const termsByField = Object.entries(searchFields).map(([field, lookup]) => [field,
  new Map([...lookup].map(([id, row]) => [id, [row.name, ...(row.aliases || []), ...(row.nicknames || [])].join(' ')])),
]);
function prepareRows(articles) {
  return articles.map(a => ({
    ...a,
    era: Math.floor(Number(C.day(a.published_at).slice(0, 4)) / 10) * 10,
    scopes: C.articleScopes(a, maps.groups, design, people),
    search: C.norm([a.title, a.byline, a.publisher, a.editorial_kind, writers.get(a.author_id)?.name, writers.get(a.author_id)?.blog_name,
      ...termsByField.flatMap(([field, lookup]) => (a[field] || []).map(id => lookup.get(id))),
      ...(a.keywords || []),
    ].join(' ')),
  }));
}
let rows = prepareRows(D.articles);
const rowsByAuthor = new Map();
function indexAuthors(articles) {
  for (const row of articles) {
    if (!rowsByAuthor.has(row.author_id)) rowsByAuthor.set(row.author_id, []);
    rowsByAuthor.get(row.author_id).push(row);
  }
}
indexAuthors(rows);
function search(items, filters) {
  const pool = items === rows && filters.author ? rowsByAuthor.get(filters.author) || [] : items;
  return C.filter(pool, filters, D.taxonomy.groups, D.taxonomy.members, D.taxonomy.categories, personNames);
}
let shown=30,selected=[],author=window.PRESET_AUTHOR||'',scope='',randomOrder,writerOrder=C.shuffle(D.authors);
function tone(key, id) {
  return design.tones[design[key][id] || design.default];
}
function filterLink(key, id) {
  const params = new URLSearchParams(location.search);
  for (const [name,value] of Object.entries(current())) {
    if (value) params.set(name,value);
    else params.delete(name);
  }
  params.set(key, id);
  if (key === 'category') params.delete('group');
  return location.pathname + '?' + params;
}
function label(key, id, name, color, destinationName = name) {
  if (!id) return `<span class="group-label" style="--label-ink:${color}">${escape(name)}</span>`;
  const description = destinationName === name ? name : name + '（' + destinationName + 'と同じ絞り込み）';
  return `<a class="group-label" style="--label-ink:${color}" href="${escape(filterLink(key,id))}" data-jump="${key}" data-value="${escape(id)}" aria-label="${escape(description)}の記事で絞り込む">${escape(name)}</a>`;
}
function groupLabels(article) {
  if (!article.group_ids.length) {
    return article.category_ids.length ? article.category_ids.map(id =>
      label('category', id, maps.categories.get(id)?.name || id, tone('categories', id))) :
      [label('category', '', 'アイドル全般', tone('categories', 'culture'))];
  }
  const title = C.norm(article.title);
  return article.group_ids.flatMap(id => {
    const group = maps.groups.get(id);
    const name = group?.name || id;
    const historical = design.historical[id];
    const ended = group?.activity_ended ? '（活動終了）' : '';
    const currentLabel = label('group', id, name + ended, tone('groups', id));
    if (!historical) return [currentLabel];
    const former = C.norm(historical.name.replace(/46$/, ''));
    const current = C.norm(name.replace(/46$/, ''));
    const overlappingNames = [name, ...group.aliases]
      .map(alias => C.norm(alias))
      .filter(alias => alias !== former && alias.includes(former))
      .sort((a, b) => b.length - a.length);
    const formerText = overlappingNames.reduce((text, alias) => text.replaceAll(alias, ''), title);
    if (historical.until && C.day(article.published_at) <= historical.until) {
      return [label('group', id, historical.name + ended, design.tones[historical.tone], name)];
    }
    if (!formerText.includes(former)) return [currentLabel];
    const formerLabel = label('group', id, historical.name + ended, design.tones[historical.tone], name);
    return title.includes(current) ? [formerLabel, currentLabel] : [formerLabel];
  });
}
function platform(writer) {
  return publisherNames[writer?.platform] || writer?.platform || '';
}
function personLink(row, text = row.name) {
  const id = encodeURIComponent(row.id);
  return `<a href="${row.page ? 'people/' + id + '/' : 'index.html?person=' + id}">${escape(text)}</a>`;
}
function groupSummary(row) {
  const labels = {current:'名簿掲載', listed_current:'名簿掲載', former:'元', no_longer_listed:'過去'};
  return Object.entries(row.groups).map(([id, relation]) => {
    const name = maps.groups.get(id)?.name;
    if (!name) return '';
    const status = labels[relation.status];
    const range = relation.start || relation.end ? ` ${relation.start || ''}〜${relation.end || ''}` : '';
    return `${name}${status ? '（' + status + range + '）' : range}`;
  }).filter(Boolean).join(' / ');
}
function renderPeople() {
  const entered = C.norm($('person-query').value);
  const query = C.personKey(entered);
  const resolved = C.personQuery(entered, personNames, D.taxonomy.groups);
  const matches = resolved.length ? resolved.map(id => people.get(id)) : query ? peopleOrder.filter(row =>
    [row.name, row.reading, ...(row.aliases || []), ...(row.nicknames || []),
      ...Object.keys(row.groups).flatMap(id => {
        const group = maps.groups.get(id);
        return group ? [group.name, ...group.aliases] : [];
      })].some(term => C.personKey(term).includes(query))) : [];
  const list = $('person-matches');
  list.innerHTML = matches.slice(0, 24).map(row =>
    `<li>${personLink(row)} <span>${row.count}件${groupSummary(row) ? ' · ' + escape(groupSummary(row)) : ''}</span></li>`).join('');
  $('person-match-count').textContent = query
    ? (matches.length > 24 ? `${matches.length}人中24人を表示。名前で絞り込めます。` : `${matches.length}人`) : '';
}
function renderPersonSummary(found, ids) {
  const box = $('person-summary');
  box.hidden = ids.length !== 1;
  if (box.hidden) return;
  const row = people.get(ids[0]);
  const groupInfo = groupSummary(row);
  const eras = [...new Set(found.map(a => a.era))].sort();
  const related = new Map();
  for (const article of found) {
    for (const id of article.person_ids || []) {
      if (id !== row.id && people.has(id)) related.set(id, (related.get(id) || 0) + 1);
    }
  }
  const links = [...related].sort((a, b) => b[1] - a[1]).slice(0, 6)
    .map(([id]) => personLink(people.get(id)));
  box.innerHTML = (row.page ? '<p class="person-cross-link">' + personLink(row, row.name + 'の人物別ページ') + '</p>' : '')
    + `<p>${escape([row.reading, groupInfo, row.roles?.join('・'), eras.map(era => era + '年代').join('・')].filter(Boolean).join(' ／ '))}</p>`
    + (links.length ? `<p>一緒に語られる人物 ${links.join(' ・ ')}</p>` : '');
}
function article(a) {
  const writer = writers.get(a.author_id);
  const topics = names(a.topic_ids,'topics');
  if (a.edition) topics.push(a.edition);
  if (a.editorial_kind) topics.push(a.editorial_kind);
  if (a.access) topics.push(a.access);
  const tags = topics.map(t=>`<span class="tag">${escape(t)}</span>`).join('');
  const peopleLinks = (a.person_ids || []).map(id => people.get(id)).filter(Boolean).map(row => personLink(row));
  return `<article class="article">
    <div class="article-kicker"><div class="article-groups">${groupLabels(a).join('')}</div></div>
    <h3><a href="${escape(a.url)}" rel="external">${escape(a.title)}</a></h3>
    <div class="article-bottom">
      <div class="meta"><a href="authors/${escape(a.author_id)}.html">${escape(a.byline || writer?.name || a.author_id)}</a>
      <span class="article-platform">${escape(a.publisher || platform(writer))}</span>
      <time datetime="${escape(a.published_at)}">${escape(C.day(a.published_at).replace(/-/g,'.'))}</time></div>
      ${tags || peopleLinks.length ? `<div class="tags">${tags}${peopleLinks.join('')}</div>` : ''}
    </div>
  </article>`;
}
function options(id,list,first){const prev=$(id).value;$(id).replaceChildren(new Option(first,''),...list.map(x=>new Option(x.name,x.id)));if(list.some(x=>x.id===prev))$(id).value=prev}
function groupOptions(){const cat=$('category').value,q=C.norm($('group-query').value);const attached=new Set(D.attachedGroups[cat] || []);options('group',D.taxonomy.groups.filter(g=>(!cat||g.category_id===cat||attached.has(g.id))&&(!q||[g.name,...g.aliases].some(n=>C.norm(n).includes(q)))),'すべてのグループ・ソロ')}
function current(){return {q:$('query').value,person:selectedPerson,category:$('category').value,group:$('group').value,topic:$('topic').value,era:$('era').value,source_kind:$('source_kind').value,author,scope}}
function renderArticles(){const f=current();const sort=$('sort').value;const found=search(sort==='random'?(randomOrder ||= C.shuffle(rows)):rows,f);if(sort==='old')found.sort((a,b)=>a.published_at.localeCompare(b.published_at));selected=$('sort').value==='balanced'?C.balanced(found):found;
$('count').textContent=`${found.length.toLocaleString()} 件`;$('articles').innerHTML=selected.length?selected.slice(0,shown).map(article).join(''):'<div class="empty"><strong>この条件では、まだ見つかりません。</strong><p>検索語を短くするか、分類・年代をひとつ外して探してみてください。</p></div>';$('more').hidden=shown>=selected.length;$('active-author').textContent=author?`${writers.get(author)?.name||author} の記事`:'';
const picks=D.pickups.filter(p=>found.some(a=>a.url===p.url));$('pickups').hidden=!picks.length||Boolean(f.q||f.person||author||f.topic||f.era||f.source_kind);$('pickup-list').innerHTML=picks.map(p=>`<div class="pickup-entry">${article(found.find(a=>a.url===p.url))}<p class="pickup-note">${escape(p.note)}</p></div>`).join('');
renderPersonSummary(found, peopleInCurrentSearch());
const params=new URLSearchParams();for(const [k,v] of Object.entries(f))if(v)params.set(k,v);if($('sort').value!=='balanced')params.set('sort',$('sort').value);history.replaceState(null,'',location.pathname+(params.size?'?'+params:''));}
function renderWriters(){const f=current();const ids=new Set(search(rows,{...f,author:''}).map(a=>a.author_id));const list=writerOrder.filter(w=>ids.has(w.id));$('count').textContent=`${list.length} 人`;$('articles').innerHTML=list.length?'<div class="writer-grid">'+list.slice(0,shown).map(w=>`<article class="writer"><p class="writer-platform">${escape(w.platform)}</p><h2><a href="authors/${escape(w.id)}.html">${escape(w.name)} <span aria-hidden="true">→</span></a></h2><p>${w.count} 記事を収録</p><p>${escape(w.groups.join(' / '))}</p><a class="writer-source" href="${escape(w.url)}" rel="external">${escape(w.blog_name || '書き手のプロフィール・サイトへ')} ↗</a></article>`).join('')+'</div>':'<div class="empty"><strong>この条件の書き手は見つかりません。</strong><p>検索語や絞り込み条件を変えてみてください。</p></div>';$('more').hidden=shown>=list.length;
const params=new URLSearchParams();for(const [k,v] of Object.entries(f))if(v)params.set(k,v);history.replaceState(null,'',location.pathname+(params.size?'?'+params:''));}
const isWriters=window.VIEW==='writers';
function clearDraw(){ $('draw-result').replaceChildren();$('draw-panel').hidden=true; }
function peopleInCurrentSearch() {
  const queried = C.personQuery(C.norm($('query').value), personNames, D.taxonomy.groups, $('group').value);
  return [...new Set([selectedPerson, ...queried].filter(Boolean))];
}
function render(){
  const group = maps.groups.get($('group').value);
  const groupLink = $('person-group-link');
  const anchor = D.personGroups?.[group?.id];
  groupLink.href = 'people/groups/' + (anchor ? '#' + anchor : '');
  groupLink.textContent = anchor ? group.name + 'の人物一覧' : 'グループ別人物一覧';
  if (group) $('results-heading').style.setProperty('--section-ink', tone('groups', group.id));
  else $('results-heading').style.removeProperty('--section-ink');
  const subjects = peopleInCurrentSearch().map(id => people.get(id).name).join('・');
  const heading = subjects || group?.name;
  $('results-heading').textContent = heading ? heading + (isWriters ? 'の書き手' : 'の記事') : isWriters ? '書き手一覧' : '記事一覧';
  for (const button of $('scope-controls').children) button.setAttribute('aria-pressed', String(button.dataset.scope === scope));
  isWriters?renderWriters():renderArticles();renderConditions();if(!archiveReady)return;window.AntennaAnalytics?.update({...current(),sort:$('sort').value},parseInt($('count').textContent.replace(/,/g,''),10)||0)
}
function renderConditions(){const f=current(),labels={category:'categories',group:'groups',topic:'topics'};const chips=[];for(const key of ['q','person','category','group','topic','era','source_kind']){if(!f[key])continue;const label=key==='q'?`検索：${f[key]}`:key==='person'?people.get(f[key]).name:key==='era'?f[key]+'年代':key==='source_kind'?$('source_kind').selectedOptions[0].textContent:maps[labels[key]].get(f[key])?.name||f[key];chips.push(`<button type="button" data-clear="${key}" aria-label="${escape(label)}の条件を解除">${escape(label)} <span aria-hidden="true">×</span></button>`)}$('active-filters').innerHTML=chips.join('');const n=['category','group','topic','era','source_kind'].filter(k=>f[k]).length;$('filter-status').textContent=n?`${n}条件 選択中`:'';for(const link of document.querySelectorAll('[data-theme]'))link.setAttribute('aria-current',String(link.dataset.theme===f.topic));}
options('category',D.taxonomy.categories,'すべての大分類');options('topic',D.taxonomy.topics,'すべてのテーマ');groupOptions();options('era',D.eras.map(n=>({id:String(n),name:n+'年代'})),'すべての年代');
for(const [key,id] of [['q','query'],['category','category'],['topic','topic'],['era','era'],['source_kind','source_kind'],['sort','sort']])if(params.has(key))$(id).value=params.get(key);groupOptions();if(params.has('group'))$('group').value=params.get('group');if(params.get('author')&&writers.has(params.get('author')))author=params.get('author');
if (scopeLabels.has(params.get('scope'))) scope = params.get('scope');
$('scope-controls').innerHTML = [...scopeLabels].map(([id,name]) =>
  `<button type="button" data-scope="${id}" aria-controls="results" aria-pressed="false">${name}</button>`).join('');
$('scope-controls').hidden = false;
$('scope-controls').addEventListener('click', event => {
  const button = event.target.closest('button[data-scope]');
  if (!button || scope === button.dataset.scope) return;
  scope = button.dataset.scope;
  shown = 30;
  clearDraw();
  render();
});
document.querySelector('.reading-main').addEventListener('click', event => {
  const link = event.target.closest('a[data-jump]');
  if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const {jump, value} = link.dataset;
  $('group-query').value = '';
  if (jump === 'category') {
    $('category').value = value;
    $('group').value = '';
  }
  groupOptions();
  if (jump === 'group') $('group').value = value;
  shown = 30;
  clearDraw();
  render();
  $('results').scrollIntoView({block:'start'});
  $('results').focus({preventScroll:true});
});
$('stats').innerHTML=`<span class="stat"><strong>${D.articleCount.toLocaleString()}</strong>記事</span><span class="stat"><strong>${D.authors.length.toLocaleString()}</strong>人の書き手</span>`;
document.body.dataset.view=isWriters?'writers':author?'author':'articles';
document.querySelector(`[data-nav="${isWriters?'writers':'articles'}"]`).setAttribute('aria-current','page');
if(isWriters)$('intro-description').textContent='ひとりの視点から、次の文章へ。気になる書き手を見つけてください。';
else if(author){const w=writers.get(author);$('intro-description').textContent=`${w?.name||author} が書いた、アイドルの考察・批評・感想。`;}
const themeCounts=D.topicCounts;
$('theme-links').innerHTML=[{id:'',name:'すべての視点'},...D.taxonomy.topics].map(t=>`<a class="theme-link" data-theme="${escape(t.id)}" href="${isWriters?'writers':'index'}.html${t.id?'?topic='+encodeURIComponent(t.id):''}">${escape(t.name)}<span>${t.id?(themeCounts[t.id] || 0):D.articleCount}</span></a>`).join('');
const desktop=matchMedia('(min-width:861px)');function indexState(){ $('topic-index').open=desktop.matches;$('discovery').open=desktop.matches; }indexState();desktop.addEventListener('change',indexState);
if(['category','group','topic','era'].some(k=>params.get(k)))$('filter-details').open=true;
$('theme-links').addEventListener('click',e=>{const link=e.target.closest('[data-theme]');if(!link||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;e.preventDefault();$('topic').value=link.dataset.theme;shown=30;clearDraw();render();$('results').scrollIntoView({block:'start'});$('results').focus({preventScroll:true});});
$('active-filters').addEventListener('click',e=>{const button=e.target.closest('[data-clear]');if(!button)return;const key=button.dataset.clear;if(key==='person')selectedPerson='';else $(key==='q'?'query':key).value='';if(key==='category')groupOptions();shown=30;clearDraw();render();$('reset').focus({preventScroll:true});});
$('search-form').addEventListener('submit',e=>{e.preventDefault();clearTimeout(timer);shown=30;clearDraw();render();window.AntennaAnalytics?.flushSearch();$('results').scrollIntoView({block:'start'});$('results').focus({preventScroll:true});});
$('close-draw').onclick=()=>{clearDraw();$('random').focus({preventScroll:true});};
for(const id of ['category','group','topic','era','source_kind','sort'])$(id).addEventListener('change',()=>{if(id==='category')groupOptions();if(id==='sort')randomOrder=undefined;shown=30;clearDraw();render()});
let timer;for(const id of ['query','group-query'])$(id).addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(()=>{if(id==='group-query')groupOptions();shown=30;clearDraw();render()},100)});
$('person-query').addEventListener('input', renderPeople);
$('reset').onclick=()=>{for(const id of ['query','category','group','group-query','topic','era','source_kind','person-query'])$(id).value='';selectedPerson='';renderPeople();groupOptions();$('sort').value='balanced';author=window.PRESET_AUTHOR||'';scope='';shown=30;clearDraw();render()};
$('more').onclick=()=>{shown+=30;render();window.AntennaAnalytics?.track('more_results',{shown_count:shown})};
for(const old of [false,true])$(old?'old-random':'random').onclick=()=>{if(!archiveReady)return;const cutoff=new Date(Date.now()-30*86400000).toISOString();const pool=search(rows,current()).filter(a=>!old||a.published_at<cutoff);const a=C.draw(pool);$('draw-panel').hidden=false;$('draw-result').innerHTML=a?article(a):'<p class="empty">この条件で抽選できる記事はありません。</p>';$('draw-heading').textContent=old?'時を越えて、めぐり合った一篇':'めぐり合った一篇';$('draw-panel').setAttribute('tabindex','-1');$('draw-panel').scrollIntoView({block:'start'});$('draw-panel').focus({preventScroll:true});window.AntennaAnalytics?.track('random_draw',{draw_type:old?'past':'all',has_result:String(Boolean(a)),article_id:a?.id||''});window.AntennaAnalytics?.observe()};
if(isWriters){$('discovery').hidden=true;$('sort').parentElement.hidden=true;$('more').textContent='さらに30人を見る';const b=document.createElement('button');b.className='quiet';b.textContent='書き手を並べ直す';b.onclick=()=>{writerOrder=C.shuffle(D.authors);render();window.AntennaAnalytics?.track('writer_shuffle')};$('active-author').append(b)}
function loadPart(url, index) {
  if (D.partsData[index]) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = url;
    script.onload = () => D.partsData[index] ? resolve() : reject(new Error(url));
    script.onerror = () => { script.remove(); reject(new Error(url)); };
    document.head.append(script);
  });
}
async function loadArchive() {
  const status = $('archive-status');
  const retry = $('archive-retry');
  const drawButtons = [$('random'), $('old-random')];
  status.hidden = false;
  status.textContent = '全記事を読み込み中です。';
  retry.hidden = true;
  drawButtons.forEach(button => { button.disabled = true; });
  try {
    await Promise.all(D.parts.map(loadPart));
    const extra = D.partsData.flatMap(part => D.unpack(part));
    D.articles = D.articles.concat(extra);
    D.partsData = [];
    const additionalRows = prepareRows(extra);
    rows = rows.concat(additionalRows);
    indexAuthors(additionalRows);
    archiveReady = true;
    randomOrder = undefined;
    status.hidden = true;
    drawButtons.forEach(button => { button.disabled = false; });
    render();
  } catch {
    status.textContent = '全記事を読み込めませんでした。';
    retry.hidden = false;
  }
}
$('archive-retry').addEventListener('click', loadArchive);
render();
if (selectedPerson && !isWriters) {
  $('results').scrollIntoView({block:'start'});
  $('results').focus({preventScroll:true});
}
if (!archiveReady) setTimeout(loadArchive, 0);
