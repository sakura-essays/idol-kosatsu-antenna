const assert=require('node:assert/strict');const C=require('../web/core.js');
assert.equal(C.day('2026-11-12T20:25:42+00:00'),'2026-11-13');assert.equal(C.day('2019-12-31T16:00:00+00:00'),'2020-01-01');assert.equal(C.day('2014-09-25'),'2014-09-25');
const a={title:'a',author_id:'a',published_at:'2014-01-01',category_ids:['jp-female'],group_ids:['perfume'],topic_ids:['live'],search:C.norm('Perfume ぐるんぐるん splicom')};const b={...a,author_id:'b',published_at:'2026-01-01',group_ids:['milk'],search:C.norm('Ｍ！ＬＫ 感想 writer')};
assert.equal(C.filter([a,b],{q:'Ｍ！ＬＫ'}).length,1);assert.equal(C.filter([a,b],{era:'2010'}).length,1);assert.equal(C.filter([a,b],{group:'perfume',q:'splicom'}).length,1);assert.equal(C.filter([a,b],{q:'not found'}).length,0);
assert.equal(C.draw([a,a,a,b],()=>0.75).author_id,'b');assert.equal(C.draw([]),null);assert.deepEqual(C.balanced([a,a,b]).map(x=>x.author_id),['a','b','a']);
const rows=Array.from({length:30000},(_,i)=>({...a,id:String(i),author_id:'w'+(i%1000)}));
assert.equal(C.filter([{...a,published_at:'2019-12-31T16:00:00+00:00'}],{era:'2020'}).length,1);
const start=performance.now();assert.equal(C.filter(rows,{q:'Perfume',group:'perfume',era:'2010'}).length,30000);assert.equal(C.balanced(rows).length,30000);const elapsed=performance.now()-start;
console.log(`Search/discovery assertions passed; 30,000 metadata rows filter + fair interleave: ${elapsed.toFixed(1)} ms (Node, not mobile browser).`);

const skew=[...Array.from({length:29001},()=>a),...Array.from({length:999},(_,i)=>({...a,author_id:'other'+i}))];const skewStart=performance.now();const interleaved=C.balanced(skew);assert.equal(interleaved.length,30000);assert.equal(new Set(interleaved.slice(0,1000).map(x=>x.author_id)).size,1000);console.log('30,000 skewed-author rows: '+(performance.now()-skewStart).toFixed(1)+' ms.');

const ive={...a,group_ids:['ive'],search:C.norm('IVE concert')};const live={...a,group_ids:['ryutist'],search:C.norm('RYUTist LAST HOME LIVE')};assert.equal(C.filter([ive,live],{q:'IVE'},[{id:'ive',name:'IVE',aliases:[]}]).length,1);console.log('Exact IVE group query excludes incidental LIVE substring.');

const design = require('../config/group-colors.json');
const groups = new Map(require('../config/taxonomy.json').groups.map(group => [group.id, group]));
function scoped(group_ids, category_ids) {
  const article = {...a, group_ids, category_ids};
  return {...article, scopes: C.articleScopes(article, groups, design)};
}
const scopedRows = [
  scoped(['bts'], ['kpop']),
  scoped(['ive'], ['kpop']),
  scoped(['akb48', 'milk'], ['48', 'jp-male']),
  scoped(['nogizaka46', 'sakurazaka46'], ['sakamichi']),
  scoped(['yoshimotozaka'], ['sakamichi']),
  scoped([], ['culture']),
  scoped([], ['jp-female']),
  scoped(['future-id'], ['overseas']),
];
assert.equal(C.filter(scopedRows, {}).length, 8);
assert.equal(C.filter(scopedRows, {scope:'women'}).length, 5);
assert.equal(C.filter(scopedRows, {scope:'men'}).length, 3);
assert.equal(C.filter(scopedRows, {scope:'cross'}).length, 4);
assert.deepEqual(C.filter(scopedRows, {scope:'cross', group:'akb48'}), [scopedRows[2]]);
assert.deepEqual(C.filter(scopedRows, {scope:'men', category:'kpop'}), [scopedRows[0]]);


const oldAndCurrent = [{id:'kinki',name:'DOMOTO',aliases:['KinKi Kids','キンキ']}];
const historic = {...a, group_ids:['kinki'], search:C.norm('KinKi Kids DOMOTO キンキ')};
assert.deepEqual(C.filter([historic], {q:'KinKi Kids'}, oldAndCurrent), [historic]);
assert.deepEqual(C.filter([historic], {q:'DOMOTO'}, oldAndCurrent), [historic]);
const solo = {id:'takuya-kimura',name:'木村拓哉',aliases:['キムタク']};
const person = {id:'kimura-takuya',name:'木村拓哉',aliases:['キムタク']};
const groupPeriod = {...a, group_ids:['smap'], member_ids:[person.id], search:C.norm('木村拓哉 キムタク SMAP')};
const soloPeriod = {...a, group_ids:[solo.id], search:C.norm('木村拓哉 キムタク ソロ')};
const incidental = {...a, search:C.norm('木村拓哉への言及')};
assert.deepEqual(C.filter([groupPeriod,soloPeriod,incidental], {q:'木村拓哉'}, [solo], [person]), [groupPeriod,soloPeriod]);

const taxonomy = require('../config/taxonomy.json');
const hpConcert = {...a, category_ids:['hello'], group_ids:['morning'], search:C.norm('モーニング娘。 プラチナ期 公演')};
assert.deepEqual(C.filter([a,hpConcert], {q:'Hello! Project'}, taxonomy.groups, taxonomy.members, taxonomy.categories), [hpConcert]);
assert.deepEqual(C.filter([a,hpConcert], {q:'ハロプロ'}, taxonomy.groups, taxonomy.members, taxonomy.categories), [hpConcert]);
assert.deepEqual(C.filter([a,hpConcert], {q:'ハロプロ', group:'c-ute'}, taxonomy.groups, taxonomy.members, taxonomy.categories), []);

const ebidanOld = {...b, category_ids:['jp-male','ebidan','stardust'], group_ids:['sakurashimeji'],
  published_at:'2015-01-01', search:C.norm('さくらしめじ Sakurashimeji EBiDAN スターダスト')};
const momocloOld = {...a, category_ids:['jp-female','stapla','stardust'], group_ids:['momoclo'],
  published_at:'2010-01-01', search:C.norm('ももいろクローバー ももいろクローバーZ スタプラ')};
const starRows = [a, ebidanOld, momocloOld];
const starFilter = filters => C.filter(starRows, filters, taxonomy.groups, taxonomy.members, taxonomy.categories);
assert.deepEqual(starFilter({q:'スタダ', era:'2010'}), [ebidanOld, momocloOld]);
assert.deepEqual(starFilter({q:'EBiDAN'}), [ebidanOld]);
assert.deepEqual(starFilter({q:'ももいろクローバー'}), [momocloOld]);
assert.deepEqual(starFilter({q:'Sakurashimeji'}), [ebidanOld]);
assert.deepEqual(starFilter({q:'さくらしめじ'}), [ebidanOld]);

const peopleIndex = C.personLookup([
  {id: 'maeda', name: '前田敦子', reading: 'まえだ あつこ', nicknames: ['あっちゃん']},
  {id: 'karin', name: '藤吉夏鈴', aliases: ['Karin Fujiyoshi']},
  {id: 'second-at', name: '別の人物', nicknames: ['あっちゃん']},
]);
const personRows = [
  {id: 'solo', group_ids: [], category_ids: ['culture'], person_ids: ['maeda'], search: '演技の観察'},
  {id: 'compare', group_ids: [], category_ids: ['culture'], person_ids: ['maeda', 'karin'], search: 'ドラマ評'},
  {id: 'mention', group_ids: [], category_ids: ['culture'], person_ids: [], search: '前田敦子'},
  {id: 'older', group_ids: ['akb48'], category_ids: ['48'], member_ids: ['maeda'], search: '公演の記録'},
];
assert.deepEqual(C.personQuery('あっちゃん', peopleIndex), []);
assert.deepEqual(C.personQuery('前田 敦子', peopleIndex), ['maeda']);
assert.deepEqual(C.filter(personRows, {q: 'まえだあつこ'}, [], [], [], peopleIndex).map(row => row.id),
  ['solo', 'compare', 'older']);
assert.deepEqual(C.filter(personRows, {q: '前田敦子、Karin Fujiyoshi'}, [], [], [], peopleIndex).map(row => row.id),
  ['compare']);
assert.deepEqual(C.filter(personRows, {person: 'karin'}, [], [], [], peopleIndex).map(row => row.id),
  ['compare']);

const arashiPeople = C.personLookup(require('../config/people.json')
  .filter(row => row.group_ids?.includes('arashi'))
  .map(row => ({...row,
    aliases: [...(row.aliases || []), ...taxonomy.members.find(member => member.id === row.id).aliases],
    groups: {arashi: {}},
  })));
const arashiRows = [
  {...a, id: 'ohno', group_ids: ['arashi'], person_ids: ['ohno-satoshi'], search: '重心の話'},
  {...a, id: 'sho', group_ids: ['arashi'], person_ids: ['sakurai-sho'], search: '言葉の選び方'},
  {...a, id: 'both', group_ids: ['arashi'], person_ids: ['ohno-satoshi', 'sakurai-sho'], search: '歌とラップ'},
  {...a, id: 'only-mention', group_ids: ['arashi'], member_ids: ['ohno-satoshi'], search: '大野智と櫻井翔の出演情報'},
  {...a, id: 'other', group_ids: ['smap'], search: 'リーダーの話'},
];
const arashiSearch = filters =>
  C.filter(arashiRows, filters, taxonomy.groups, taxonomy.members, taxonomy.categories, arashiPeople).map(row => row.id);
assert.deepEqual(arashiSearch({q:'大野くん'}), ['ohno', 'both']);
assert.deepEqual(arashiSearch({q:'桜井翔'}), ['sho', 'both']);
assert.deepEqual(arashiSearch({q:'嵐 リーダー'}), ['ohno', 'both']);
assert.deepEqual(arashiSearch({q:'大ちゃん', group:'arashi'}), ['ohno', 'both']);
assert.deepEqual(arashiSearch({q:'リーダー'}), ['other']);
assert.deepEqual(arashiSearch({q:'大野智、翔くん'}), ['both']);
assert.deepEqual(C.personQuery('MJ', arashiPeople), []);
assert.deepEqual(C.personQuery('arashi mj', arashiPeople, taxonomy.groups), ['matsumoto-jun']);
