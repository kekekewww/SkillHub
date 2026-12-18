"use strict";
const $=id=>document.getElementById(id);
const labels={active:'已發布',staging:'暫存',validated:'通過審核',deprecated:'已停用',revoked:'已撤銷',returned:'已退回',pending:'待索引',ready:'已完成',running:'進行中',failed:'失敗',pending_review:'待審',approved:'已核准'};
const label=k=>Object.hasOwn(labels,k)?labels[k]:k;
const node=(tag,t='',cls='')=>{const e=document.createElement(tag);e.textContent=t;e.className=cls;return e};
const pretty=o=>JSON.stringify(o,null,2);
const notice=t=>$('notice').textContent=t;
const safe=fn=>async e=>{try{notice('');await fn(e)}catch(err){notice(err.message)}};
const btn=(t,fn)=>{const b=node('button',t);b.type='button';b.onclick=safe(fn);return b};
let actor='',items=[],generation=0,searchId=0,timer,docId=0,pairing=0,debounce,sessionTimer,jobId=0;
const selected=new Set(),pageSize=24;
const roles={reader:'搜尋已發布技能，閱讀原文和公開附件。',manager:'建立語意索引，檢索技能及驗證決策。',reviewer:'檢查內容、來源及可公開的附件。',publisher:'核對審核結論，管理版本發布及撤銷。',importer:'預覽檔案並送入暫存。',auditor:'查閱版本及授權紀錄。'};
const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('skillhub-session'):null;
function resetPage(){
 actor='';pairing++;searchId++;docId++;jobId++;
 clearTimeout(timer);clearTimeout(debounce);clearInterval(sessionTimer);
 document.body.hidden=true;
 items=[];pendingItems=[];selected.clear();generation=0;
 if($('drawer').open)$('drawer').close();
 for(const key of ['q','pendingQuery','goal','targetScope','mapping','card','md','file','folder','cardFile'])$(key).value='';
 for(const key of ['user','cards','ranking','matches','detail','title','doc','pendingList','work','results','issues','tree','inventory','pairInfo'])$(key).replaceChildren();
 document.querySelectorAll('section,nav').forEach(el=>el.hidden=true);
 location.replace('/');
}
if(channel)channel.onmessage=()=>{if(actor||$('pair').disabled)resetPage()};
async function api(path,body,key){
 const headers={};
 if(key)headers['Idempotency-Key']=key;
 if(body&&!(body instanceof FormData)){headers['Content-Type']='application/json';body=JSON.stringify(body)}
 const r=await fetch('/v1/'+path,{method:body?'POST':'GET',headers,body,cache:'no-store',redirect:'error',credentials:'same-origin'});
 if(r.status===204)return null;
 const data=await r.json().catch(()=>({}));
 if(!r.ok){
  if(r.status===401&&actor)resetPage();
  const reason={401:'登入已失效，請重新配對',403:'身分沒有操作權限，請確認配對身分',404:'查無可讀版本',409:'資料已變動或預覽失效，請重新整理或預覽',410:'版本已失效，請重新查詢',413:'傳輸超過上限',422:'請檢查資料格式與當前狀態',429:'佇列已滿，請稍後重試',503:'模型或服務無法使用，請檢查本機程序'}[r.status];
  throw Object.assign(new Error([reason,data.message,data.code||r.status].filter(Boolean).join(' · ')),{status:r.status});
 }
 return data;
}
function tab(id){
 clearTimeout(timer);
 document.querySelectorAll('section').forEach(s=>s.hidden=s.id!==id);
 document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-current',String(b.dataset.tab===id)));
 if(id==='jobs')return jobs();
 if(id==='waiting')return waiting();
}
for(const b of document.querySelectorAll('[data-tab]'))b.onclick=safe(()=>tab(b.dataset.tab));
const command=role=>'/opt/homebrew/bin/uv run --offline --no-project --python 3.12 python -I -B ~/Developing/SkillHub/ops/pair.py'+(role==='reader'?'':' '+role);
$('role').onchange=()=>{
 pairing++;$('pairInfo').replaceChildren();$('pair').disabled=false;
 const role=$('role').value;
 const launcher={reader:'開啟 SkillHub.command',manager:'ops/開啟 SkillHub 管理.command',importer:'ops/開啟 SkillHub 匯入.command'}[role];
 $('shortcut').textContent=launcher?'在專案資料夾雙擊「'+launcher+'」即可登入。':'在這台 Mac 的「終端機」執行下方指令。';
 $('hint').textContent=roles[role];$('cmd').textContent=command(role);$('launch').textContent='複製登入指令';
};
$('role').onchange();
$('launch').onclick=safe(async()=>{
 try{await navigator.clipboard.writeText($('cmd').textContent);$('launch').textContent='已複製，請貼到終端機'}
 catch{throw Error('請手動複製下方登入指令。')}
});
$('exit').onclick=safe(async()=>{
 await api('pair/logout',{});channel?.postMessage('logout');resetPage();
});
$('pair').onclick=safe(async()=>{
 const id=++pairing,role=$('role').value;
 $('pair').disabled=true;
 try{
  const p=await api('pair/start',{role});
  if(id!==pairing)return;
  if(!/^[a-f0-9]{12}$/.test(p.code))throw Error('配對格式無效，請重試。');
  const expires=Date.now()+p.expires_in_seconds*1000;
  const approve=command('reader')+' '+role+' '+p.code;
  const copy=btn('複製配對指令',async()=>{
   try{await navigator.clipboard.writeText(approve);copy.textContent='已複製配對指令'}
   catch{throw Error('請手動複製配對指令。')}
  });
  $('pairInfo').replaceChildren(node('p','核對身分「'+$('role').selectedOptions[0].text+'」與配對碼 '+p.code+'，兩分鐘內在本機終端機執行。'),node('code',approve),copy);
  while(Date.now()<expires){
   await new Promise(done=>setTimeout(done,2000));
   if(id!==pairing)return;
   const r=await api('pair/poll',{});
   if(id!==pairing)return;
   if(r?.actor===role)return await enter(role,true);
  }
  throw Error('配對已逾時，請重新申請。');
 }catch(err){if(err.status===409)throw Error('配對已逾時或已替換，請重新申請。');throw err}
 finally{if(id===pairing){$('pair').disabled=false;$('pairInfo').replaceChildren()}}
});
async function verifySession(){
 if(actor&&(await api('session')).actor!==actor)resetPage();
}
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&actor)verifySession().catch(()=>{})});
window.addEventListener('pageshow',e=>{if(e.persisted)resetPage()});
async function enter(role,replaced=false){
 if(!Object.hasOwn(roles,role))throw Error('此身分無法使用技能庫。');
 if(replaced)channel?.postMessage('replace');
 actor=role;$('role').value=role;
 try{await refresh()}catch(err){actor='';throw err}
 $('user').textContent=$('role').selectedOptions[0].text;
 $('exit').hidden=document.querySelector('nav').hidden=false;
 document.querySelectorAll('[data-role]').forEach(b=>b.hidden=!b.dataset.role.split(' ').includes(actor));
 tab('library');clearInterval(sessionTimer);sessionTimer=setInterval(()=>verifySession().catch(()=>{}),30000);
}
async function bootstrap(){
 const fragment=location.hash;
 if(fragment)history.replaceState(null,'',location.pathname);
 $('role').disabled=$('launch').disabled=$('pair').disabled=true;
 try{
  if(fragment.startsWith('#ticket=')){
   if(!/^#ticket=[A-Za-z0-9_-]{43}$/.test(fragment))throw Error('登入連結格式無效，請重新執行登入指令。');
   let r;
   try{r=await api('pair/redeem',{ticket:fragment.slice(8)})}
   catch{throw Error('一次性登入連結已失效或服務無法連線，請重新執行登入指令。')}
   return await enter(r.actor,true);
  }
  let r;
  try{r=await api('session')}catch(err){if(err.status===401)return;throw err}
  await enter(r.actor);
 }finally{$('role').disabled=$('launch').disabled=$('pair').disabled=false}
}
window.addEventListener('hashchange',()=>{if(location.hash.startsWith('#ticket='))location.reload()});
const readable=i=>['manager','reader','reviewer'].includes(actor)&&i.status!=='revoked';
const namespaceOf=i=>i.namespace||i.skill_id.split('/')[0];
const displayName=n=>n==='blender'?'Blender':n;
const scope=(name)=>name?{namespace:name}:{};
function fillScopes(names){
 for(const key of ['namespace','indexScope','trialScope']){
  const old=$(key).value;
  $(key).replaceChildren(new Option('全庫',''),...names.map(n=>new Option(displayName(n),n)));
  if(names.includes(old))$(key).value=old;
 }
 $('knownScopes').replaceChildren(...names.map(n=>new Option(displayName(n),n)));
}
function candidates(){
 const ns=$('trialScope').value,list=items.filter(i=>i.status==='active'&&(!ns||namespaceOf(i)===ns));
 for(const k of ['a','b'])$(k).replaceChildren(...list.map(i=>new Option(i.skill_id,i.version_id)));
 if(list.length>1)$('b').selectedIndex=1;
 document.querySelector('[value="choice"]').disabled=list.length<2;
 document.querySelector('[value="abc"]').disabled=!list.length;
 $('trialHint').textContent=!list.length?'此範圍沒有已發布技能。':list.length<2?'手選測試需要兩個技能，仍可比較 A / B / C。':'';
 $('results').replaceChildren();
}
$('trialScope').onchange=candidates;
async function refresh(){
 const data=await api('catalog');
 if(data.actor!==actor){resetPage();return}
 items=data.items;generation=data.generation;selected.clear();
 $('generation').textContent='第 '+generation+' 代';
 fillScopes([...new Set(data.namespaces||items.map(namespaceOf))].sort());
 $('filter').replaceChildren(new Option('全部狀態',''));
 for(const k of new Set(items.map(i=>i.status)))$('filter').add(new Option(label(k),k));
 $('filter').hidden=['reader','manager'].includes(actor);
 candidates();
 $('scope').textContent=roles[actor]+(['reader','manager'].includes(actor)?' 描述需求即可，搜尋預設同時比對語意與關鍵字。只查固定字詞或名稱時，按「只用關鍵字」。':'');
 $('keyword').disabled=!items.length||!$('q').value.trim();
 $('rebuild').disabled=true;
 await search();
}
$('refresh').onclick=safe(refresh);
async function read(i,path,valid){
 let text='',offset=0;
 do{
  if(!valid())return '';
  const d=await api('browse',{version_id:i.version_id,logical_path:path,offset,byte_limit:65536});
  text+=d.text??('二進位檔 · '+d.size+' bytes · '+d.sha256);
  if(d.next_offset!=null&&d.next_offset<=offset)throw Error('附件讀取進度異常，請重新開啟。');
  offset=d.next_offset;
 }while(offset);
 return text;
}
function renderCard(i,hit,excerpt){
 const card=node('article'),meta=node('div','','row'),actions=node('div','','row');
 meta.append(node('span',displayName(namespaceOf(i)),'pill'),node('small',label(i.status)+' · 索引 '+label(i.index_status)));
 if(actor==='manager'){
  const box=node('input');box.type='checkbox';box.checked=selected.has(i.version_id);
  box.setAttribute('aria-label','選取 '+i.skill_id);
  box.onchange=()=>{
   if(box.checked)selected.add(i.version_id);else selected.delete(i.version_id);
   $('rebuild').disabled=!selected.size;
  };
  meta.prepend(box);actions.append(btn('重建索引',()=>index([i.version_id])));
 }
 actions.prepend(btn('開啟詳情',()=>detail(i)));
 card.append(meta,node('h2',i.skill_id),node('p',i.description),node('small',i.revision.slice(0,12)+' · '+i.resources.length+' 份附件'));
 if(hit)card.append(node('p','命中 '+(hit==='@card'?'名稱或用途':hit)+(excerpt?'\n'+excerpt:''),'hit'));
 card.append(actions);$('cards').append(card);
}
async function search(semantic=true,offset=0){
 const current=++searchId,query=$('q').value.trim(),ns=$('namespace').value,status=$('filter').value;
 $('cards').replaceChildren();$('ranking').replaceChildren();$('pages').hidden=true;
 $('matches').textContent=semantic&&query&&['reader','manager'].includes(actor)?'Gemma 正在比對…':'搜尋中…';
 const filtered=items.filter(i=>(!ns||namespaceOf(i)===ns)&&(!status||i.status===status));
 let total=0;
 try{
  if(query&&['reader','manager'].includes(actor)){
   const start=performance.now();
   const r=await api('search',{query,...scope(ns),semantic,limit:pageSize,offset});
   if(current!==searchId)return;
   if(r.generation!==generation)throw Error('庫中版本已變動，請重新整理。');
   const catalog=new Map(filtered.map(i=>[i.version_id,i]));
   const mode=r.mode==='hybrid'?'Gemma 語意與關鍵字':'關鍵字與全文';
   const why=r.degraded_reasons?.map(k=>({policy_blocked:'查詢不適用語意比對',index_pending:'尚未建立索引',index_incomplete:'部分技能尚未完成索引',embedding_unavailable:'向量模型暫時無法使用'})[k]||k).join('、');
   $('ranking').append(node('p',[mode,Math.round(performance.now()-start)+' ms',semantic&&r.mode!=='hybrid'?'本次未使用語意結果':'',why?'降級原因 · '+why:''].filter(Boolean).join(' · ')));
   total=r.total;
   for(const row of r.items){
    const i=catalog.get(row.version_id);
    if(!i||i.revision!==row.revision)throw Error('版本或範圍已變動，請重新整理。');
    renderCard(i,row.match_path,row.excerpt);
   }
  }else{
   const norm=t=>t.normalize('NFKC').toLocaleLowerCase(),words=norm(query).split(/\s+/).filter(Boolean);
   for(const i of filtered){
    let hit='',excerpt='';
    const match=t=>words.every(w=>norm(t).includes(w));
    if(query){
     if(match([i.skill_id,i.description,i.revision,...i.resources].join(' ')))hit='名稱、用途或檔名';
     else if(readable(i))for(const p of ['SKILL.md',...i.resources]){
      const t=await read(i,p,()=>current===searchId);
      if(current!==searchId)return;
      if(match(t)){hit=p;const pos=norm(t).indexOf(words[0]);excerpt=t.slice(Math.max(0,pos-32),pos+70);break}
     }
     if(!hit)continue;
    }
    if(total>=offset&&total<offset+pageSize)renderCard(i,hit,excerpt);
    total++;
   }
  }
  $('matches').textContent=total+' / '+filtered.length+' 個版本'+(query&&!['manager','reader','reviewer'].includes(actor)?' · 此角色僅搜尋中繼資料':'')+(total?'':items.length?' · 尚無符合條件的技能，請更換關鍵字或分類。':actor==='importer'?' · 請到匯入預覽新增檔案。':' · 尚無可見技能，請確認發布狀態。');
  $('pages').hidden=total<=pageSize;
  $('page').textContent=(offset+1)+'–'+Math.min(offset+pageSize,total)+' / '+total;
  $('back').disabled=offset===0;$('next').disabled=offset+pageSize>=total;
  for(const [button,step] of [['back',-pageSize],['next',pageSize]])$(button).onclick=safe(async()=>{await search(semantic,offset+step);$('matches').scrollIntoView()});
 }catch(err){
  if(current!==searchId)return;
  $('matches').textContent='檢索失敗，請重新搜尋。';throw err
 }
}
$('keyword').onclick=safe(()=>{clearTimeout(debounce);return search(false)});
$('q').oninput=()=>{
 $('keyword').disabled=!items.length||!$('q').value.trim();searchId++;clearTimeout(debounce);
 debounce=setTimeout(safe(()=>search()),250);
};
$('q').onkeydown=safe(e=>{if(e.key==='Enter'&&!e.isComposing){clearTimeout(debounce);return search()}});
$('namespace').onchange=$('filter').onchange=safe(()=>{
 selected.clear();$('rebuild').disabled=true;clearTimeout(debounce);return search();
});
$('close').onclick=()=>$('drawer').close();
$('drawer').onclose=()=>{docId++;$('doc').replaceChildren()};
function detail(i){
 $('title').textContent=i.skill_id+' · '+label(i.status);
 const p=i.provenance||{},box=$('detail'),paths=['SKILL.md',...i.resources],links=node('div','','row');
 box.replaceChildren(node('p',i.description),node('small','版本 '+i.revision),node('small','分類 '+displayName(namespaceOf(i))+' · 公開附件 '+(i.public_resources||i.resources).length+' 份'),node('p',['來源 '+(p.source_id||'待查'),p.revision,p.credit,p.rights,'原來源 · '+label(i.source_status||p.status||'待查')].filter(Boolean).join(' · ')),node('p',i.rights_evidence?'本包覆核 · '+i.rights_evidence+' · '+(i.rights_scope||'範圍待查'):'本包尚無授權覆核證據'),node('small','使用回報 '+(i.usage??'未知')+'　驗證證據 '+(i.evidence?.join('、')||'尚無')),links);
 async function open(path){
  const id=++docId,d=$('doc');d.textContent='載入中…';
  try{
   const text=await read(i,path,()=>docId===id);if(docId!==id)return;
   d.replaceChildren(node('strong',path));let pos=0;
   for(const match of text.matchAll(/\[([^\]\n]{1,256})\]\(([^()\n]{1,512})\)/g)){
    const target=path.slice(0,path.lastIndexOf('/')+1)+match[2].replace(/^\.\//,'').split('#')[0];
    if(!paths.includes(target))continue;
    d.append(text.slice(pos,match.index),btn(match[0],()=>open(target)));pos=match.index+match[0].length;
   }
   d.append(text.slice(pos));d.scrollIntoView({block:'nearest'});
  }catch(err){if(id===docId)d.textContent=err.message}
 }
 if(readable(i)){for(const path of paths)links.append(btn(path,()=>open(path)));open(paths[0])}
 else $('doc').textContent='此角色或狀態僅可讀中繼資料。'+i.resources.join('、');
 if(['reviewer','publisher'].includes(actor)&&i.status!=='revoked'){
  const review=actor==='reviewer',form=node('form'),action=node('select'),reason=node('input'),evidence=node('input'),response=node('p');
  action.setAttribute('aria-label','審核或發布動作');
  for(const [k,t] of Object.entries(review?{accept:'接受',return:'退回',reverify:'複驗'}:{activate:'發布',deprecate:'停用',rollback:'回滾',revoke:'永久撤銷'}))action.add(new Option(t,k));
  for(const [input,hint] of [[reason,'操作理由'],[evidence,'驗證證據 ID']]){input.required=true;input.placeholder=hint;input.setAttribute('aria-label',hint)}
  const rights=node('input');rights.placeholder='授權證據 ID（接受時必填）';rights.setAttribute('aria-label',rights.placeholder);form.append(action,reason);
  const usage=node('textarea'),attachments=node('fieldset'),choices=[];
   if(review){
   usage.placeholder='核准使用範圍（必填）';usage.setAttribute('aria-label',usage.placeholder);usage.maxLength=1024;
   attachments.append(node('legend','允許讀者取用的附件'),node('small','只勾選已核實可公開的檔案。未勾選時僅公開入口 SKILL.md。'));
   for(const path of i.resources){
    const row=node('label'),box=node('input');box.type='checkbox';box.value=path;
    row.append(box,' '+path);attachments.append(row);choices.push(box);
   }
   form.append(evidence,rights,usage,attachments);
   action.onchange=()=>{
    const accept=action.value==='accept';
    rights.required=usage.required=accept;
    usage.hidden=rights.hidden=!accept;
    attachments.hidden=!accept||!choices.length;
   };
   action.onchange();
  }
  form.append(node('button','送出'),response);
  form.onsubmit=async e=>{
   e.preventDefault();if(!confirm(action.selectedOptions[0].text+' '+i.skill_id+' ？'))return;
   try{let data={action:action.value,reason:reason.value};
    await api(review?'reviews':'releases',review?{...data,version_id:i.version_id,evidence:[evidence.value],...(action.value==='accept'?{rights_evidence:rights.value.trim(),rights_scope:usage.value.trim(),public_resources:choices.filter(c=>c.checked).map(c=>c.value)}:{})}:{...data,version_ids:[i.version_id],expected_generation:generation,idempotency_key:crypto.randomUUID()});
    $('drawer').close();await refresh();notice('已完成變更');
   }catch(err){response.textContent=err.message}
  };
  box.append(form);
 }
 $('drawer').showModal();
}
let pendingItems=[],asOf='';
function renderPending(){
 const q=$('pendingQuery').value.trim().normalize('NFKC').toLocaleLowerCase();
 const list=pendingItems.filter(i=>[i.namespace,i.name,i.origin,i.reason].join(' ').normalize('NFKC').toLocaleLowerCase().includes(q));
 $('pendingList').replaceChildren();
 $('pendingStatus').textContent=asOf?list.length+' / '+pendingItems.length+' 項待審 · 盤點時間 '+new Date(asOf).toLocaleString():'未附本機盤點資料。';
 for(const i of list){
  const row=node('article');
  row.append(node('small',displayName(i.namespace)+' · '+({installed:'本機已安裝',shared:'共用庫',openbot:'OpenBot 清單','installed+shared':'本機與共用庫'})[i.origin]+' · '+i.reason),node('h2',i.name),node('p',i.copies+' 筆紀錄 · '+(i.variants?i.variants+' 個可辨識版本':'僅有清單，無法辨識版本')));
  $('pendingList').append(row);
 }
}
async function waiting(){
 $('pendingStatus').textContent='正在讀取本機盤點…';$('pendingList').replaceChildren();pendingItems=[];
 try{const r=await api('pending');pendingItems=r.items;asOf=r.as_of;renderPending()}
 catch(err){$('pendingStatus').textContent='待審目錄暫時無法讀取，不影響已發布技能。';throw err}
}
$('pendingQuery').oninput=renderPending;
$('reloadPending').onclick=safe(waiting);
async function index(ids,all=false,retry=false){
 if(!all&&!ids.length)throw Error('請先選取要重建的版本');
 if(ids.length>256)throw Error('請分批重建，每次最多選 256 個版本。');
 if(!all&&!retry)$('indexScope').value=$('namespace').value;
 const ns=$('indexScope').value;
 const d=await api('index',{version_ids:ids,all_pending:all,retry,...(all?scope(ns):{})});
 $('queue').textContent='本次加入 '+d.jobs+' 個工作。'+(d.jobs?'每個工作可能包含多個段落，完成後會更新進度。':'沒有新增工作。');await tab('jobs');
}
$('pending').onclick=safe(()=>index([],true));
$('rebuild').onclick=safe(()=>index([...selected]));
$('poll').onclick=safe(jobs);
$('indexScope').onchange=safe(()=>{$('queue').textContent='';return jobs()});
async function jobs(){
 clearTimeout(timer);
 const id=++jobId,ns=$('indexScope').value;
 $('pending').disabled=true;
 const d=await api('index'+(ns?'?namespace='+encodeURIComponent(ns):''));
 if(id!==jobId)return;
 $('profile').textContent=d.profile_id;
 $('work').replaceChildren();
 const counts={pending:0,ready:0,running:0,failed:0};
 for(const j of d.items)counts[j.index_status]++;
 $('summary').textContent=d.items.length+' 個版本　'+Object.entries(counts).map(([key,n])=>label(key)+' '+n).join(' · ')+(counts.running?'　每 3 秒更新':'');
 $('pending').disabled=!counts.pending&&!counts.failed;
 if(!d.items.length)$('work').append(node('p','沒有可索引的已發布版本。請先由匯入員送件，再由審核者與發布者完成審核及發布。'));
 for(const j of d.items){
  const item=items.find(i=>i.version_id===j.version_id);
  if(item)item.index_status=j.index_status;
  const card=node('article'),bar=node('progress');
  bar.max=j.total||1;bar.value=j.index_status==='ready'?bar.max:j.done;bar.setAttribute('aria-label','處理進度');
  card.append(node('strong',item?.skill_id||j.version_id),node('p',label(j.index_status)+(j.total?' · 完成 '+j.done+' / '+j.total+' 個工作':'')),bar);
  if(j.index_status==='failed')card.append(btn('重試失敗工作',()=>index([j.version_id],false,true)));
  $('work').append(card);
 }
 if(!$('jobs').hidden&&counts.running)timer=setTimeout(safe(jobs),3000);
}
function decisionName(choice,candidates){
 if(choice==='NONE')return '無適用技能（NONE）';
 if(!choice)return '未取得建議';
 const id=typeof choice==='string'&&/^[A-Z]$/.test(choice)&&candidates?.[choice.charCodeAt(0)-65]?.skill_id;
 return id?id+'（'+choice+'）':'無法對應候選技能';
}
function comparisonSummary(f,variant){
 const lines=[];
 if(variant==='C'){
  const d=f?.decision;
  lines.push('模型建議 · '+decisionName(d?.choice,f?.candidates));
  lines.push('建議採用狀態 · '+(d?.adopted===true?'已採用':d?.adopted===false?'未採用':'未提供'));
 }
 const actual=Array.isArray(f?.skills)?f.skills.map(s=>s.skill_id).join('、')||'未選取':'未提供';
 lines.push('實際選取 · '+actual);
 return lines;
}
$('trial').onsubmit=safe(async e=>{
 e.preventDefault();const state=$('goal').value.trim(),out=$('results'),expected=$('expected').value;
 if(!state)throw Error('請填寫任務需求');
 out.replaceChildren();
 const manual=['a','b'].map(id=>items.find(i=>i.version_id===$(id).value));
 const namespace=$('trialScope').value||null,profiles=await api('index'),task_id='ui-'+crypto.randomUUID();
 async function measure(title,path,body,version){
  const card=node('article');card.append(node('h2',title),node('small',version),node('p','運算中…'));out.append(card);
  const start=performance.now();
  try{
   const r=await api(path,body);
   const f=r.facets?.[0],reason=r.degraded_reasons?.join('、');
   if(path==='decide'){
    card.lastChild.textContent='手選測試建議 · '+decisionName(r.choice,manual);
    if(expected)card.append(node('p','預期 · '+decisionName(expected,manual)+(r.match==null?'':r.match?' · 符合預期':' · 與預期不符')));
   }else{
    const [first,...rest]=comparisonSummary(f,body.variant);
    card.lastChild.textContent=first;
    for(const line of rest)card.append(node('p',line));
    card.append(node('small',[r.mode,reason?'降級 · '+reason:'',f?.status,f?.reason].filter(Boolean).join(' · ')));
   }
   card.append(node('pre',pretty(f||r)));
  }catch(err){card.lastChild.textContent=err.message}
  card.append(node('small','往返耗時 '+Math.round(performance.now()-start)+' ms'));
 }
 if(e.submitter?.value==='abc'){
  for(const [variant,title,model] of [['A','A 詞法','精確與全文'],['B','B 融合',profiles.profile_id],['C','C 選擇性決策',profiles.profile_id+' / '+profiles.decide_profile_id]]){
   await measure(title,'resolve',{schema:1,project_id:'global',namespace,task_id,operation_id:crypto.randomUUID(),variant,facets:[{id:'probe',goal:state,constraints:[]}],limit_per_facet:3},'設定 · '+model);
  }
 }else{
  if(!manual[0]||!manual[1]||manual[0]===manual[1])throw Error('請選取兩個不同候選');
  await measure('Decider · 建議','decide',{state,criteria:{A:manual[0].description,B:manual[1].description,NONE:'兩項皆不適用'},...(expected?{expected}:{})},profiles.decide_profile_id);
 }
});

safe(bootstrap)();
