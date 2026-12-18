// Synthetic DOM and API fixtures. No real browser, clipboard, account, or network.
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const script=readFileSync(join(__dirname,'../../server/static/ui.js'),'utf8');
class Element{
 constructor(){this.value='';this.children=[];this.dataset={};this.textContent='';this.hidden=true}
 get selectedOptions(){return [{text:this.value}]}
 setAttribute(k,v){this[k]=v}
 append(...values){this.children.push(...values)}
 prepend(...values){this.children.unshift(...values)}
 add(value){this.append(value)}
 replaceChildren(...values){this.textContent='';this.children=values}
}
const rows=['notes','blender'].map((namespace,i)=>({namespace,skill_id:namespace+'/example',version_id:String(i),revision:'abcd',description:'測試',resources:[],status:'active',index_status:'ready'}));
async function page(role,fragment=''){
 const fields=new Map(),get=id=>{if(!fields.has(id))fields.set(id,new Element());return fields.get(id)};
 get('role').value='reader';get('keyword').dataset.role='reader manager';get('rebuild').dataset.role='manager';
 const sections=['login','library','jobs','waiting','lab','intake'].map(id=>Object.assign(get(id),{id}));
 const document={
  body:{hidden:false},getElementById:get,createElement:()=>new Element(),addEventListener:()=>{},
  querySelector:get,querySelectorAll:key=>({'[data-role]':[get('keyword'),get('rebuild')],section:sections,'section,nav':sections}[key]||[])
 };
 const location={hash:fragment,pathname:'/',replace(url){this.redirect=url}};
 const history={replaceState(_state,_title,url){assert.equal(url,'/');location.hash=''}};
 const requests=[];
 async function fetch(path,options){
  assert.equal(options.credentials,'same-origin');assert.equal(location.hash,'');
  const payload=options.body&&JSON.parse(options.body);
  requests.push([path,payload]);
  let data={},status=200;
  if(path==='/v1/session'||path==='/v1/pair/redeem'){
   if(!role)status=401;
   data={actor:role};
  }else if(path==='/v1/catalog'){
   data={actor:role,generation:3,items:rows,namespaces:['blender','notes']};
  }else if(path==='/v1/search'){
   data={generation:3,items:[rows[0]],total:1,mode:'lexical_only',degraded_reasons:['index_pending']};
  }else if(path==='/v1/pending'){
   data={items:[{name:'Example',origin:'shared',copies:1,variants:1,namespace:'notes',reason:'待審'}],as_of:'2026-12-18T01:00:00+08:00'};
  }else if(path!=='/v1/pair/logout')throw Error('Unexpected request');
  return {ok:status===200,status,json:async()=>data};
 }
 const sandbox={document,window:{addEventListener:()=>{}},location,history,fetch,performance,FormData,
  clearTimeout,clearInterval,setInterval:()=>0,Option:class{constructor(text,value){this.text=text;this.value=value}}};
 vm.createContext(sandbox);
 await vm.runInContext(script,sandbox);
 assert.equal(get('notice').textContent,'');
 return {get,sandbox,requests,location};
}
async function test(){
 const blank=await page(null);
 assert.equal(blank.get('role').value,'reader');
 assert.equal(blank.get('library').hidden,true);
 const reader=await page('reader','#ticket='+'Z'.repeat(43));
 assert.equal(reader.requests[0][0],'/v1/pair/redeem');
 assert.equal(reader.requests[0][1].ticket.length,43);
 assert.equal(reader.get('library').hidden,false);
 assert.equal(reader.get('rebuild').hidden,true);
 assert.equal(reader.get('keyword').hidden,false);
 assert.equal(reader.get('cards').children.length,2);
 reader.get('q').value='撮影 分析';
 await reader.get('q').onkeydown({key:'Enter'});
 assert.equal(reader.requests.at(-1)[1].semantic,true);
 assert.match(reader.get('ranking').children[0].textContent,/本次未使用語意結果/);
 await reader.get('keyword').onclick();
 assert.equal(reader.requests.at(-1)[1].semantic,false);
 assert.equal(reader.requests.at(-1)[1].namespace,undefined);
 assert.match(reader.get('ranking').children[0].textContent,/尚未建立索引/);
 reader.get('namespace').value='notes';
 await reader.get('namespace').onchange();
 assert.equal(reader.requests.at(-1)[1].namespace,'notes');
 assert.equal(reader.requests.at(-1)[1].semantic,true);
 assert.equal(reader.get('cards').children.length,1);
 await reader.get('exit').onclick();
 assert.equal(reader.requests.at(-1)[0],'/v1/pair/logout');
 assert.equal(reader.get('q').value,'');
 assert.equal(reader.get('cards').children.length,0);
 assert.equal(reader.location.redirect,'/');
 const manager=await page('manager');
 assert.equal(manager.get('rebuild').hidden,false);
 await vm.runInContext("tab('waiting')",manager.sandbox);
 assert.equal(manager.get('pendingList').children.length,1);
 manager.get('pendingQuery').value='temp';
 manager.get('goal').value='private';
 vm.runInContext("resetPage()",manager.sandbox);
 assert.equal(manager.get('pendingList').children.length,0);
 assert.equal(manager.get('pendingQuery').value,'');
 assert.equal(manager.get('goal').value,'');
 assert.equal(manager.get('waiting').hidden,true);
 assert.equal(vm.runInContext("items.length+pendingItems.length+selected.size",manager.sandbox),0);
}
test().catch(err=>{console.error(err);process.exitCode=1});
