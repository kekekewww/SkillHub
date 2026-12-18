"use strict";
let pack,preview,operation,importId,report,exclude=Object.create(null);
const encoder=new TextEncoder();
const progress=t=>$('progress').textContent=t;
const invalidate=()=>{preview=null;$('stage').disabled=true;progress('資料已變動，請重新預覽。')};
for(const k of ['mapping','card','md','targetScope'])$(k).oninput=invalidate;
async function choose(f){
 if(!f||f.size>33554432)throw Error('請選擇小於 32 MiB 的檔案');
 invalidate();pack=f;report=null;exclude=Object.create(null);
 for(const id of ['tree','inventory','issues'])$(id).replaceChildren();
 $('picked').textContent=f.name+' · '+f.size+' bytes';
 $('mapping').value='';$('card').value='';$('cardFile').value='';
 $('editor').hidden=true;
 if(/\.md$/i.test(f.name)){
  const t=await f.text();$('editor').hidden=false;
  $('md').value=t.startsWith('---')?t:'---\nname: \ndescription: \n---\n\n'+t;
  $('editor').open=!t.startsWith('---');
 }
 progress('已選擇原件，請先預覽，再核對來源卡。');
}
$('apply').onclick=safe(()=>choose(new File([$('md').value],'SKILL.md')));
$('file').onchange=safe(e=>choose(e.target.files[0]));
$('cardFile').onchange=safe(async e=>{invalidate();const f=e.target.files[0];if(f.size>262144)throw Error('來源卡過大');$('card').value=await f.text()});
$('draft').onclick=safe(()=>{
 if(!report)throw Error('請先預覽以取得原件摘要');
 const card=JSON.parse($('card').value||'{"source_id":"","revision":"","credit":"","rights":"","status":"pending_review"}');
 card.entries=JSON.parse($('mapping').value||pretty(report.manifest)).skills.map(s=>s.entry);card.input_sha256=report.input_hash;
 $('card').value=pretty(card);invalidate();
});
$('saveMap').onclick=safe(()=>{
 if(!report&&!$('mapping').value)throw Error('請先預覽');
 const a=node('a');a.download='skillpack.json';a.href=URL.createObjectURL(new Blob([$('mapping').value||pretty(report.manifest)]));a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
});
// Store-only ZIP with UTF-8 paths, deterministic metadata and no directory extraction.
async function folder(rows){
 if(!rows.length||rows.length>1000||rows.reduce((n,[,f])=>n+f.size,0)>33554432)throw Error('資料夾超過上限或為空');
 const local=[],central=[];
 let offset=0,cd=0;
 const fields=(...nums)=>{const b=new Uint8Array(nums.length*2),v=new DataView(b.buffer);nums.forEach((x,i)=>v.setUint16(i*2,x,true));return b};
 const word=n=>[n,n>>>16];
 const wrapped=rows.some(([p])=>p.split('/').length===2&&p.endsWith('/skillpack.json'));
 for(let [p,f] of rows){
  if(wrapped)p=p.slice(p.indexOf('/')+1);
  if(!p||p.startsWith('/')||p.includes('\\')||p.split('/').some(s=>!s||s==='.'||s==='..')||p.length>512||f.size>16777216)throw Error('無效相對路徑或檔案過大');
  const name=encoder.encode(p),raw=new Uint8Array(await f.arrayBuffer());
  let crc=-1;
  for(const b of raw){crc^=b;for(let i=0;i<8;i++)crc=(crc>>>1)^((crc&1)?0xedb88320:0)}
  const common=[20,2048,0,0,33,...word(~crc),...word(raw.length),...word(raw.length),name.length,0];
  local.push(fields(0x4b50,0x0403,...common),name,raw);
  central.push(fields(0x4b50,0x0201,20,...common,0,0,0,0,0,...word(offset)),name);
  offset+=30+name.length+raw.length;cd+=46+name.length;
 }
 await choose(new File([...local,...central,fields(0x4b50,0x0605,0,0,rows.length,rows.length,...word(cd),...word(offset),0)],'folder.zip'));
}
$('folder').onchange=safe(e=>folder([...e.target.files].map(f=>[f.webkitRelativePath,f])));
$('drop').ondragover=e=>e.preventDefault();
$('drop').ondrop=safe(async e=>{
 e.preventDefault();const dt=e.dataTransfer;
 if(dt.items.length!==1)throw Error('一次僅接受一個項目');
 const root=dt.items[0].webkitGetAsEntry?.();
 if(!root?.isDirectory)return choose(dt.files[0]);
 const rows=[];
 async function walk(entry,prefix){
  if(prefix.length>512||rows.length>=1000)throw Error('目錄超過上限');
  const p=prefix+entry.name;
  if(entry.isFile)rows.push([p,await new Promise((ok,no)=>entry.file(ok,no))]);
  else if(entry.isDirectory){
   const reader=entry.createReader();
   for(;;){const batch=await new Promise((ok,no)=>reader.readEntries(ok,no));if(!batch.length)break;for(const x of batch)await walk(x,p+'/')}
  }else throw Error('拒絕非一般檔案');
 }
 await walk(root,'');await folder(rows);
});
function render(r){
 const warnings=[...r.risks,...r.errors,...r.warnings,...r.unassigned.map(p=>'尚無歸屬 · '+p)];
 $('issues').textContent=warnings.join('\n');
 const tree=$('tree'),inventory=$('inventory');
 tree.replaceChildren(node('h2','技能與附件'));inventory.replaceChildren(node('h2','逐檔排除'));
 const counts=new Map();
 for(const s of r.skills)for(const f of s.files)counts.set(f.source,(counts.get(f.source)||0)+1);
 for(const s of r.skills){
  const branch=node('details');branch.open=true;
  branch.append(node('summary',s.name+' · '+({new:'新技能',changed:'新版',unchanged:'已存在'})[s.result]),node('p',s.description),node('small','新版本 '+s.revision));
  for(const v of s.existing)branch.append(node('small',label(v.status)+' '+v.revision));
  for(const f of s.files)branch.append(node('p',f.path+' · '+f.role+' · '+f.size+' bytes'),node('small',f.source+' → 唯讀 · 共用 '+counts.get(f.source)+' 次'));
  tree.append(branch);
 }
 for(const f of r.files){
  if(f.path==='skillpack.json')continue;
  const l=node('label'),box=node('input'),reason=node('input');
  box.type='checkbox';box.checked=Object.hasOwn(exclude,f.path);reason.hidden=!box.checked;reason.placeholder='必填排除理由';reason.value=exclude[f.path]||'';reason.setAttribute('aria-label','排除理由 '+f.path);
  box.onchange=reason.oninput=()=>{invalidate();reason.hidden=!box.checked;if(box.checked)exclude[f.path]=reason.value;else delete exclude[f.path]};
  l.append(box,' 排除 '+f.path+(f.risk?' · '+f.risk:''));inventory.append(l,reason);
 }
}
function fields(){
 const ns=$('targetScope').value;if(!/^[a-z0-9][a-z0-9_-]{0,31}$/.test(ns))throw Error('請選擇或輸入有效分類，再重新預覽。');
 const f=new FormData();f.append('namespace',ns);f.append('file',pack);f.append('manifest',$('mapping').value.trim());f.append('provenance',$('card').value.trim());f.append('exclusions',JSON.stringify(exclude));return f;
}
$('preview').onclick=safe(async()=>{
 if(!pack)throw Error('請先選取檔案');
 invalidate();const original=pack,form=fields();
 progress('上傳與安全檢查中…');$('preview').disabled=true;
 try{
  const r=await api('imports',form);
  if(original!==pack||['namespace','manifest','provenance','exclusions'].some(k=>form.get(k)!==fields().get(k)))return;
  report=r;render(r);preview=r.preview_id;operation=crypto.randomUUID();
  if(!$('mapping').value)$('mapping').placeholder=pretty(r.manifest);
  progress(r.can_stage?'確認前請核對全部附件和警示，有效至 '+new Date(r.expires_at*1000).toLocaleTimeString():'請修正下列問題，再重新預覽。');
  $('stage').disabled=!r.can_stage;
 }catch(err){progress('檢查失敗，可修正後重試。');throw err}finally{$('preview').disabled=false}
});
$('stage').onclick=safe(async()=>{
 if(!preview||!confirm('核對來源與警示後，將 '+report.skills.length+' 個版本送至 '+$('targetScope').value+' 分類暫存？'))return;
 const f=fields();f.append('confirm',preview);$('stage').disabled=true;progress('送入暫存中…');
 try{
  const r=await api('imports',f,operation);importId=r.import_id;preview=null;
  $('check').hidden=false;progress('已處理 '+r.version_ids.length+' 個版本，請查詢審核與發布進度。');await refresh();
 }catch(err){if(err.status===409)invalidate();else{$('stage').disabled=!preview;progress('請用原操作重試。')}throw err}
});
$('check').onclick=safe(async()=>{
 const r=await api('imports/'+encodeURIComponent(importId));
 progress(r.items.map(v=>v.skill_id+' · '+label(v.status)+' · 索引 '+label(v.index_status)).join('　'));
});
