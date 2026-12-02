"""Read-only project cards; all data is retrieved through the existing token gate."""
PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>AWO | Projects</title>
<style nonce="__CSP_NONCE__">:root{color-scheme:light dark;font:16px/1.6 system-ui}body{max-width:66rem;margin:3rem auto;padding:0 1rem}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(16rem,1fr));gap:1rem}article,details{border:1px solid #8995a4;border-radius:12px;padding:1rem}h2{margin:0}button{font:inherit;cursor:pointer}small{display:block}details{margin:.5rem 0}</style>
<h1 id="title">项目总览</h1><button id="back" hidden>返回总览</button> <button id="refresh">刷新</button><p id="msg" role="status"></p><main></main>
<script nonce="__CSP_NONCE__">
const token=location.hash.slice(1);history.replaceState(null,'',location.pathname);
const main=document.querySelector('main'), msg=document.querySelector('#msg'),back=document.querySelector('#back');
const labels={unknown:'⚪ 状态待核实',decision:'🟠 等我决定',blocked:'🔴 卡住',review:'🟣 待审核',running:'🟢 运行中',idle:'⚪ 空闲'};
let key='',seq=0;
function add(parent,tag,text){const e=document.createElement(tag);e.textContent=text;parent.append(e);return e}
function fold(card,name,body){const d=add(card,'details','');add(d,'summary',name);add(d,'p',body)}
async function show(k){key=k;const n=++seq;back.hidden=!k;main.replaceChildren();msg.textContent='读取中…';
try{const resp=await fetch('/api/board'+(k?'?project='+encodeURIComponent(k):''),{headers:{'X-Dashboard-Token':token}});if(!resp.ok)throw Error();
const rows=await resp.json();if(seq!==n)return;msg.textContent=rows.length?'只读 · 按当前台账显示':'尚未登记项目';
for(const r of rows){const c=add(main,'article','');add(c,'h2',r.project);add(c,'strong',labels[r.state]);add(c,'p','活跃任务 '+(r.active??'—')+' · 待决定 '+(r.decisions??'—'));if(r.decisions)add(c,'small',r.action);add(c,'small',r.brief);
if(!k){add(c,'button','查看项目').onclick=()=>show(r.project);continue}
for(const t of r.tasks||[]){const d=add(c,'details','');add(d,'summary',t.label+' · '+t.state);add(d,'p',t.evidence?'已登记验收证据':'暂无验收证据');if(t.digest)fold(d,'技术详情',t.digest)}
fold(c,'执行者','已登记执行者：'+(r.executors??'—'));fold(c,'能力','常驻 / 按需 / 禁用：'+(r.capabilities?[r.capabilities.resident,r.capabilities.on_demand,r.capabilities.disabled].join(' / '):'—'))}}
catch{if(seq===n)msg.textContent='读取失败，请从本机面板启动入口重新打开。'}}
back.onclick=()=>show('');document.querySelector('#refresh').onclick=()=>show(key);show('');
</script></html>"""
