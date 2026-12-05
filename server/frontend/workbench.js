(function(){
'use strict';
var $=function(id){return document.getElementById(id)};
// 开源：离开主站也能跑——主站的 account-switch.js 没加载时用一个本地小替身；<body data-host="xiaowo"> 才显示主站专属入口
var XWAccounts=window.XWAccounts||{hydrate:function(list){var a=null;try{a=localStorage.getItem('wb-account')}catch(e){}
  var ok=list.some(function(x){return x.id===a});return{active:ok?a:((list.find(function(x){return x.status==='connected'})||list[0]||{}).id)}},
  select:function(id){try{localStorage.setItem('wb-account',id)}catch(e){}}};
var HOME_URL=document.body.getAttribute('data-home')||'/';
if(document.body.getAttribute('data-host')!=='xiaowo')document.querySelectorAll('.host-only').forEach(function(el){el.hidden=true});
var state={accounts:[],projects:[],sessions:[],profiles:[],files:{},limits:{},collaboration:{},projectId:null,session:null,messages:[],busy:false,fileTarget:'new',pending:{new:[],chat:[]},selected:{new:new Set(),chat:new Set()}};
var PREF='xw:workbench-prefs-v2', MAX_FILE=200*1024*1024;

function esc(s){var d=document.createElement('span');d.textContent=s==null?'':String(s);return d.innerHTML}
function fmtBytes(n){n=Number(n)||0;if(n>=1073741824)return(n/1073741824).toFixed(1)+' GB';if(n>=1048576)return(n/1048576).toFixed(1)+' MB';if(n>=1024)return Math.round(n/1024)+' KB';return n+' B'}
function ago(ms){var d=Date.now()-(Number(ms)||0),m=Math.floor(d/60000);if(m<1)return'刚刚';if(m<60)return m+' 分钟';var h=Math.floor(m/60);if(h<24)return h+' 小时';return Math.floor(h/24)+' 天'}
function copyText(t,btn){
  function done(ok){if(!btn){toast(ok?'已复制':'复制失败，请长按手动复制');return}btn.textContent=ok?'已复制 ✓':'复制失败';btn.classList.toggle('done',ok);clearTimeout(btn._t);btn._t=setTimeout(function(){btn.textContent='复制';btn.classList.remove('done')},1600)}
  function legacy(){var ta=document.createElement('textarea');ta.value=t;ta.setAttribute('readonly','');ta.style.cssText='position:fixed;top:0;left:0;opacity:0;font-size:16px';document.body.appendChild(ta);ta.focus();ta.select();ta.setSelectionRange(0,t.length);var ok=false;try{ok=document.execCommand('copy')}catch(e){}document.body.removeChild(ta);done(ok)}
  if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(t).then(function(){done(true)},legacy)}else legacy();
}
function toast(t){var el=$('toast');el.textContent=t;el.classList.add('on');clearTimeout(toast.t);toast.t=setTimeout(function(){el.classList.remove('on')},2600)}
function openVeil(id,on){if(!on&&id==='filesVeil'){state.manageFiles=false;var b1=document.getElementById('filesManage');if(b1)b1.textContent='整理'}if(!on&&id==='statusVeil'){state.manageArtifacts=false;var b2=document.getElementById('artifactManage');if(b2)b2.textContent='整理'}$(id).classList.toggle('on',on);document.body.style.overflow=on?'hidden':''}
function currentProject(){return state.projects.find(function(x){return x.id===state.projectId})||null}
function currentAccount(){var id=$('accountSelect').value;return state.accounts.find(function(x){return x.id===id})||null}
function pref(){try{return JSON.parse(localStorage.getItem(PREF)||'{}')}catch(e){return{}}}
function savePref(){localStorage.setItem(PREF,JSON.stringify({projectId:state.projectId,account:$('accountSelect').value,model:$('modelSelect').value,effort:$('effortSelect').value,profile:$('profileSelect').value}))}
async function api(url,opt){var r=await fetch(url,opt);var data=null;try{data=await r.json()}catch(e){}if(!r.ok)throw new Error((data&&data.detail)||('HTTP '+r.status));return data}

function renderAccounts(){
  var registry=XWAccounts.hydrate(state.accounts), active=registry.active;
  var sel=$('accountSelect');sel.innerHTML=state.accounts.map(function(a){var ready=a.status==='connected';return'<option value="'+esc(a.id)+'" '+(a.id===active?'selected':'')+' '+(!ready?'disabled':'')+'>'+esc(a.name)+' · '+(ready?'可用':a.status==='offline'?'离线':'等待接入')+'</option>'}).join('');
  if(!sel.value){var r=state.accounts.find(function(a){return a.status==='connected'});if(r)sel.value=r.id}
  $('controlName').textContent=(state.accounts.find(function(a){return a.id===sel.value})||{}).name||'双号';
  $('accountCards').innerHTML=state.accounts.map(function(a){var ready=a.status==='connected',on=a.id===sel.value;return'<div class="account-card '+(ready?'ready ':'')+(on?'active':'')+'"><i></i><div><b>'+esc(a.name)+'</b><small>'+esc(a.home||'独立 VPS')+' · '+esc(ready?'已连接':a.status==='offline'?'当前离线':'等待 bridge')+'</small></div><button data-account="'+esc(a.id)+'" '+(!ready?'disabled':'')+'>'+(on?'已选':'选他')+'</button></div>'}).join('');
}

function renderProfiles(){var p=pref();$('profileSelect').innerHTML=state.profiles.map(function(x){return'<option value="'+esc(x.id)+'">'+esc(x.name)+'</option>'}).join('');if(state.profiles.some(function(x){return x.id===p.profile}))$('profileSelect').value=p.profile}
function renderProject(){
  var p=currentProject(),sel=$('projectSelect');
  var vis=state.projects.filter(function(x){return!x.archived||x.id===state.projectId});
  sel.innerHTML=vis.map(function(x){return'<option value="'+esc(x.id)+'">'+esc(x.name)+'</option>'}).join('');
  sel.hidden=vis.length<2;if(p)sel.value=p.id;
  $('projectName').textContent=p?p.name:'建立第一个项目';$('projectIcon').textContent=p?(p.name||'P').slice(0,1).toUpperCase():'＋';
  $('projectMeta').textContent=p?((p.kind==='git'?'GitHub · '+String(p.git_remote||'').split('/').slice(-2).join('/').replace(/\.git$/,''):'文件项目')+(p.branch?' · '+p.branch:'')):'仓库或文件项目';
  $('filesProjectName').textContent=p?p.name:'当前项目';renderSessions();renderDrawerFiles();
}
function renderSessions(){
  var all=state.sessions.filter(function(s){return s.project_id===state.projectId}),rows=all.filter(function(s){return state.showArchived?s.archived:!s.archived}),nArch=all.filter(function(s){return s.archived}).length;
  var html=rows.map(function(s){var a=state.accounts.find(function(x){return x.id===(s.selected_account||s.account_id)});return'<div class="session-row" data-session="'+esc(s.id)+'"><b>'+esc(s.title)+'</b><p>'+esc(a?a.name:(s.selected_account||''))+' · '+esc(s.model)+' · '+esc(s.effort)+'</p><time>'+ago(s.updated_ms)+'</time><span class="row-acts"><button class="row-act" data-rename-session="'+esc(s.id)+'">改名</button><button class="row-act" data-archive-session="'+esc(s.id)+'" data-archived="'+(s.archived?'0':'1')+'">'+(s.archived?'找回':'收起')+'</button></span></div>'}).join('');
  if(!rows.length)html='<div class="empty">'+(state.showArchived?'没有收起的窗口。':'这个项目还没有工作窗口。<br>从上面写下第一件事，它会一直留在这里。')+'</div>';
  if(nArch||state.showArchived)html+='<button class="inline-link" id="toggleArchived">'+(state.showArchived?'‹ 回到窗口列表':'看收起的窗口（'+nArch+'）')+'</button>';
  $('sessionList').innerHTML=html;
}
function renderDrawerFiles(){var rows=(state.files[state.projectId]||[]),selected=state.selected[state.session?'chat':'new'];$('drawerFiles').innerHTML=rows.length?rows.map(function(f){return'<div class="drawer-file '+(selected.has(f.id)?'on':'')+'" data-existing-file="'+esc(f.id)+'"><div class="df-main"><b>'+esc(f.name)+'</b><small>'+fmtBytes(f.size)+' · '+(selected.has(f.id)?'已带进下一条':'点一下选中')+'</small></div>'+(state.manageFiles?'<button class="x-del" data-delete-file="'+esc(f.id)+'" aria-label="删除">×</button>':'')+'</div>'}).join(''):'<div class="empty">这里还没有文件。上传后，同一项目的任何窗口都能选用。</div>'}
function renderFileChips(target){var box=$(target==='new'?'newFileChips':'chatFileChips'),pending=state.pending[target],selected=state.selected[target],known=(state.files[state.projectId]||[]).filter(function(f){return selected.has(f.id)});var html=pending.map(function(f,i){return'<span class="file-chip"><span>'+esc(f.name)+'</span><button data-remove-pending="'+target+':'+i+'">×</button></span>'}).join('');html+=known.map(function(f){return'<span class="file-chip"><span>'+esc(f.name)+'</span><button data-remove-known="'+target+':'+esc(f.id)+'">×</button></span>'}).join('');box.innerHTML=html}

function qa(s){return String(s).replace(/"/g,'&quot;')}
function fileRef(x){x=String(x||'').trim();if(!x||/^[a-z][a-z0-9+.-]*:/i.test(x)||x.indexOf('//')===0)return null;if(x.charAt(0)==='/')return projRel(x);x=x.replace(/^\.\//,'');return x.indexOf('..')>=0?null:x}
function mdInline(s){
  var keep=[];function hold(h){keep.push(h);return '\u0001'+(keep.length-1)+'\u0001'}
  // 图片：项目里的文件直接显示，点开放大；https 外链图也显示
  s=s.replace(/!\[([^\]\n]*)\]\(([^)\s]+)\)/g,function(_,alt,u){var rel=fileRef(u);if(rel)return hold('<img class="chat-img" alt="'+qa(alt)+'" data-preview-path="'+qa(rel)+'" src="'+qa(artifactUrl(rel,true))+'">');if(/^https:\/\//.test(u))return hold('<img class="chat-img" alt="'+qa(alt)+'" src="'+qa(u)+'">');return _});
  // 链接到项目文件：点开预览
  s=s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g,function(_,txt,u){var rel=fileRef(u);return rel?hold('<a href="#" class="file-link" data-preview-path="'+qa(rel)+'">'+txt+'</a>'):_});
  // 代码里或正文里写出的项目绝对路径：也变成可点的预览链接
  s=s.replace(/`([^`\n]+)`/g,function(_,c){var rel=/^\/[^\s]*\/projects\/[^\s]+\.[A-Za-z0-9]{1,8}$/.test(c)?projRel(c):null;return hold(rel?'<a href="#" class="file-link" data-preview-path="'+qa(rel)+'"><code>'+c+'</code></a>':'<code>'+c+'</code>')});
  s=s.replace(/(\/(?:[A-Za-z0-9._-]+\/)+projects\/[^\s<>"'）)，。、；]+\.[A-Za-z0-9]{1,8})/g,function(m){var rel=projRel(m);return rel?hold('<a href="#" class="file-link" data-preview-path="'+qa(rel)+'">'+m.split('/').pop()+'</a>'):m});
  // 正文里光秃秃的网址也能点（[字](网址) 的留给后面处理）
  s=s.replace(/(^|[^("'=\w\/])(https?:\/\/[^\s<>"'）)\]，。、；！？]+)/g,function(_,pre,u){var t=(u.match(/[.,;:!?]+$/)||[''])[0];if(t)u=u.slice(0,-t.length);return pre+hold('<a href="'+u+'" target="_blank" rel="noopener noreferrer">'+u+'</a>')+t});
  return restoreInline(s,keep)}
function restoreInline(s,keep){
  s=s
    .replace(/\*\*([^*\n]+)\*\*/g,'<b>$1</b>').replace(/__([^_\n]+)__/g,'<b>$1</b>')
    .replace(/(^|[^*\w])\*([^*\n]+)\*(?!\*)/g,'$1<i>$2</i>')
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)"]+)\)/g,'<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return s.replace(/\u0001(\d+)\u0001/g,function(_,i){return keep[+i]});
}
function md(src){
  var codes=[],text=esc(src||'').replace(/```[^\n]*\n([\s\S]*?)```/g,function(_,c){codes.push('<div class="codebox"><button type="button" class="copy-btn" data-copy-code>复制</button><pre><code>'+c.replace(/\n$/,'')+'</code></pre></div>');return '\u0000'+(codes.length-1)+'\u0000'});
  var lines=text.split('\n'),out=[],para=[],list=null,tbl=[];
  function flushPara(){if(para.length){out.push('<p>'+para.map(mdInline).join('<br>')+'</p>');para=[]}}
  function flushList(){if(list){out.push('<'+list.t+'>'+list.items.map(function(x){return'<li>'+mdInline(x)+'</li>'}).join('')+'</'+list.t+'>');list=null}}
  function flushTbl(){if(tbl.length){var rows=tbl.filter(function(r){return!/^\|?\s*:?-{2,}/.test(r.replace(/\s/g,''))||/[^|:\-\s]/.test(r)});
    out.push('<div class="tbl"><table>'+rows.map(function(r,i){var cells=r.replace(/^\s*\||\|\s*$/g,'').split('|');var tag=i===0?'th':'td';return'<tr>'+cells.map(function(c){return'<'+tag+'>'+mdInline(c.trim())+'</'+tag+'>'}).join('')+'</tr>'}).join('')+'</table></div>');tbl=[]}}
  function flushAll(){flushPara();flushList();flushTbl()}
  lines.forEach(function(l){
    var m;
    if(/^\u0000\d+\u0000$/.test(l.trim())){flushAll();out.push(l.trim());return}
    if(/^\s*\|.*\|\s*$/.test(l)){flushPara();flushList();tbl.push(l);return}else flushTbl();
    if(!l.trim()){flushPara();flushList();return}
    if((m=l.match(/^(#{1,4})\s+(.*)$/))){flushAll();out.push('<h'+(m[1].length+2)+'>'+mdInline(m[2])+'</h'+(m[1].length+2)+'>');return}
    if((m=l.match(/^\s*(?:[-*+•])\s+(.*)$/))){flushPara();if(!list||list.t!=='ul'){flushList();list={t:'ul',items:[]}}list.items.push(m[1]);return}
    if((m=l.match(/^\s*\d+[.)、]\s+(.*)$/))){flushPara();if(!list||list.t!=='ol'){flushList();list={t:'ol',items:[]}}list.items.push(m[1]);return}
    if((m=l.match(/^&gt;\s?(.*)$/))){flushAll();out.push('<blockquote>'+mdInline(m[1])+'</blockquote>');return}
    if(/^\s*(-{3,}|\*{3,})\s*$/.test(l)){flushAll();out.push('<hr>');return}
    if(list){flushList()}
    para.push(l);
  });
  flushAll();
  return out.join('').replace(/\u0000(\d+)\u0000/g,function(_,i){return codes[+i]});
}
function stepTitle(s){var inp=String(s.input||''),m;try{var o=JSON.parse(inp);m=o.command||o.file_path||o.path||o.pattern||o.url||o.description||''}catch(e){m=inp.split('\n')[0]}m=String(m||'').replace(/\s+/g,' ');return (s.tool||'工具')+(m?' · '+(m.length>70?m.slice(0,70)+'…':m):'')}
function stepFile(s){if(!/^(Write|Edit|MultiEdit|NotebookEdit)$/.test(s.tool||''))return null;try{var o=JSON.parse(s.input||'{}');return projRel(o.file_path||o.notebook_path)}catch(e){return null}}
function noteHTML(s){if(s.kind==='thinking')return'<details class="step think"><summary><i>✻</i><span>思考</span></summary><div class="think-body">'+esc(s.text||'')+'</div></details>';return'<div class="step-note md">'+md(s.text||'')+'</div>'}
function stepHTML(s){if(s.kind)return noteHTML(s);var pf=stepFile(s),pvb=pf?'<button class="pv-btn" data-preview-path="'+esc(pf)+'">预览</button>':'';var st=s.output===''&&!s.done?'<i class="spin"></i>':(s.is_error?'<i class="bad">✕</i>':'<i class="ok">✓</i>');return'<details class="step" data-step="'+esc(s.id)+'"><summary>'+st+'<span>'+esc(stepTitle(s))+'</span>'+pvb+'</summary>'+(s.input?'<pre class="in">'+esc(s.input)+'</pre>':'')+(s.output?'<pre class="out'+(s.is_error?' err':'')+'">'+esc(s.output)+'</pre>':'')+'</details>'}
function stepsHTML(steps,open){if(!steps||!steps.length)return'';var n=steps.filter(function(s){return!s.kind}).length;return'<details class="steps"'+(open?' open':'')+'><summary>过程'+(n?' · 做了 '+n+' 步':'')+'</summary>'+steps.map(function(s){s.done=true;return stepHTML(s)}).join('')+'</details>'}
function userBody(text,files){var t=String(text||''),long=t.length>260||t.split('\n').length>7;
  return(long?'<div class="utext clamp">'+esc(t)+'</div><button type="button" class="more-btn" data-more>展开全部</button>':esc(t))+msgFilesHTML(files)}
// ---- v38 图片一摞：连着的 ≥2 张图叠成一摞，手指左右滑；点开全屏看大图（也能滑）----
// 图片一摞：几张真的叠在一起（后面的歪一点、远一点），左右甩最上面那张 → 它飞出去塞回最底下，下一张浮上来，像洗牌
function stackHTML(srcs){return'<div class="img-stack" data-cur="0"><div class="deck">'+srcs.map(function(x,i){var r=Math.min(i,3);return'<img class="card" src="'+qa(x)+'" data-stack-i="'+i+'" data-r="'+(i>3?'far':r)+'" style="z-index:'+(srcs.length-i)+'" alt="" loading="'+(i<3?'eager':'lazy')+'" draggable="false">'}).join('')+'</div><span class="count">1/'+srcs.length+'</span></div>'}
function layoutDeck(st){var cards=st.querySelectorAll('.card'),n=cards.length,cur=+st.dataset.cur||0;cards.forEach(function(c,i){var r=((i-cur)%n+n)%n;c.dataset.r=r>3?'far':String(r);c.style.zIndex=n-r});var ct=st.querySelector('.count');if(ct)ct.textContent=(cur+1)+'/'+n}
var DK=null;
document.addEventListener('pointerdown',function(e){var c=e.target.closest&&e.target.closest('.img-stack .card');if(!c||c.dataset.r!=='0'||e.button>0)return;var st=c.closest('.img-stack');if(st.querySelectorAll('.card').length<2)return;DK={c:c,st:st,x:e.clientX,y:e.clientY,t:Date.now(),dx:0,mode:null,id:e.pointerId}});
document.addEventListener('pointermove',function(e){if(!DK||e.pointerId!==DK.id)return;var dx=e.clientX-DK.x,dy=e.clientY-DK.y;
  if(!DK.mode){if(Math.abs(dx)<6&&Math.abs(dy)<6)return;DK.mode=Math.abs(dx)>Math.abs(dy)?'x':'y';if(DK.mode==='x'){DK.c.classList.add('dragging');try{DK.c.setPointerCapture(e.pointerId)}catch(_){}}else{DK=null;return}}
  DK.dx=dx;DK.c.style.transform='translate('+dx+'px,'+(-Math.abs(dx)*.05)+'px) rotate('+(dx/16)+'deg)';
  var nx=DK.st.querySelector('.card[data-r="1"]');if(nx){var k=1-Math.min(1,Math.abs(dx)/140);nx.style.transform='translate('+(14*k)+'px,'+(-8*k)+'px) rotate('+(4*k)+'deg) scale('+(1-.05*k)+')'}},{passive:true});
function endDeck(e){if(!DK||(e&&e.pointerId!==DK.id))return;var d=DK;DK=null;if(d.mode!=='x')return;
  d.st.dataset.dragged='1';setTimeout(function(){delete d.st.dataset.dragged},400);d.c.classList.remove('dragging');
  var nx=d.st.querySelector('.card[data-r="1"]'),v=Math.abs(d.dx)/Math.max(1,Date.now()-d.t);
  if(Math.abs(d.dx)>60||v>.45)deckShuffle(d.st,d.c,d.dx<0?-1:1);else{d.c.style.transform='';if(nx)nx.style.transform=''}}
document.addEventListener('pointerup',endDeck);document.addEventListener('pointercancel',endDeck);
function deckShuffle(st,top,side){var cards=st.querySelectorAll('.card'),n=cards.length;
  top.style.transform='translate('+(side*125)+'%,-14px) rotate('+(side*20)+'deg)';
  setTimeout(function(){st.dataset.cur=((+st.dataset.cur||0)+1)%n;layoutDeck(st);cards.forEach(function(c){c.style.transform=''})},170)}
function enhanceStacks(root){if(!root)return;
  root.querySelectorAll('.bubble.md,.step-note').forEach(function(b){var run=[];
    function isImgPara(el){if(el.tagName!=='P'||!el.querySelector('img.chat-img'))return false;var t=el.cloneNode(true);t.querySelectorAll('img,br').forEach(function(x){x.remove()});return!t.textContent.trim()}
    function flush(){var srcs=[];run.forEach(function(p){p.querySelectorAll('img.chat-img').forEach(function(i){srcs.push(i.getAttribute('src'))})});
      if(srcs.length>=2){var w=document.createElement('div');w.innerHTML=stackHTML(srcs);run[0].replaceWith(w.firstChild);run.slice(1).forEach(function(p){p.remove()})}run=[]}
    Array.from(b.children).forEach(function(el){if(isImgPara(el))run.push(el);else flush()});flush()})}
function openLightbox(srcs,start){var lb=$('lightbox');if(!lb){lb=document.createElement('div');lb.id='lightbox';lb.className='lightbox';document.body.appendChild(lb)}
  lb.innerHTML='<div class="lb-strip">'+srcs.map(function(x){return'<div class="lb-cell"><img src="'+qa(x)+'" alt=""></div>'}).join('')+'</div>'+(srcs.length>1?'<span class="count">'+(start+1)+'/'+srcs.length+'</span>':'')+'<button type="button" class="lb-close" aria-label="关闭">×</button>';
  lb.hidden=false;document.body.classList.add('lb-open');var st=lb.querySelector('.lb-strip');requestAnimationFrame(function(){st.scrollLeft=st.clientWidth*start})}
function closeLightbox(){var lb=$('lightbox');if(lb){lb.hidden=true;lb.innerHTML=''}document.body.classList.remove('lb-open')}
document.addEventListener('scroll',function(e){var t=e.target;if(!t||!t.classList||!(t.classList.contains('strip')||t.classList.contains('lb-strip')))return;
  var i=Math.round(t.scrollLeft/Math.max(1,t.clientWidth)),c=t.parentNode.querySelector('.count');if(c)c.textContent=(i+1)+'/'+t.children.length},true);
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeLightbox()});
function fileUrl(id,inline){return'/api/workbench/files/'+encodeURIComponent(id)+(inline?'?inline=1':'')}
function msgFilesHTML(ids){if(!ids||!ids.length)return'';var all=state.files[state.projectId]||[];
  var imgIds=ids.filter(function(id){var f=all.find(function(x){return x.id===id});return f&&PV.img.test(f.name)&&!/\.svg$/i.test(f.name)});
  var stack='';if(imgIds.length>=2){stack=stackHTML(imgIds.map(function(id){return fileUrl(id,1)}));ids=ids.filter(function(id){return imgIds.indexOf(id)<0})}
  if(!ids.length)return'<div class="msg-files">'+stack+'</div>';
  return'<div class="msg-files">'+stack+ids.map(function(id){var f=all.find(function(x){return x.id===id});
  if(!f)return'<span class="msg-file gone">文件已删除</span>';
  if(PV.img.test(f.name)&&!/\.svg$/i.test(f.name))return'<a class="msg-img" href="'+fileUrl(id,1)+'" target="_blank" rel="noopener"><img alt="'+qa(f.name)+'" src="'+fileUrl(id,1)+'" loading="lazy"></a>';
  return'<a class="msg-file" href="'+fileUrl(id,1)+'" target="_blank" rel="noopener"><span>📎 '+esc(f.name)+'</span><small>'+fmtBytes(f.size)+'</small></a>'}).join('')+'</div>'}
// 成员表（开源用）：谁在这个工作台里、住哪台机器——中控 bootstrap 给；老中控没给时用主站默认
/* >>> site-defaults */
var DEFAULT_MEMBERS=[{id:'main',kind:'claude',name:'主号',host:'local',home:'',aliases:[]}],DEFAULT_HOSTS={local:'本机'};
var FALLBACK_PROFILES=[{id:'work',name:'工作 · 清爽'},{id:'warm',name:'温和 · 保留语气'},{id:'none',name:'无额外人设'}];
/* <<< site-defaults */
state.members=DEFAULT_MEMBERS;state.hosts=DEFAULT_HOSTS;
var WHO={};function rebuildWho(){WHO={root:'root 执行器',her:'你'};state.members.forEach(function(m){WHO[m.id]=m.name})}rebuildWho();
function hostName(h){return(state.hosts&&state.hosts[h])||h||''}
function handoffHTML(m){var h=m.handoff;if(!h)return'';
  if(h.from==='her'){var st2={codex_queued:'已交给 Codex，等他来领…',codex_running:'Codex 正在做…',codex_done:'Codex 做完了，结果在下面',codex_failed:'Codex 报告失败，结果在下面'}[h.status]||h.status;return'<div class="handoff-card mini" data-msg="'+esc(m.id)+'"><div class="hc-st">你 → <b>Codex</b> · '+esc(st2)+'</div></div>'}var st={pending:'',approved:'已批准，交给了'+WHO[h.to],rejected:'你没批准',codex_pending:'Codex 还没接进来，先记下了',codex_queued:'已交给 Codex，等他来领…',codex_running:'Codex 正在做…',codex_done:'Codex 做完了，结果在下面',codex_failed:'Codex 报告失败，结果在下面'}[h.status]||h.status;
  return'<div class="handoff-card" data-msg="'+esc(m.id)+'"><div class="hc-head">'+esc(WHO[h.from]||'')+' → <b>'+esc(WHO[h.to]||h.to)+'</b></div><div class="hc-task md">'+md(h.task)+'</div>'+
  (h.status==='pending'?'<div class="hc-act"><button class="soft-btn" data-handoff="reject">不行</button><button class="primary" data-handoff="approve">批准，交给'+esc(WHO[h.to]||h.to)+'</button></div>':'<div class="hc-st">'+esc(st)+'</div>')+'</div>'}
function rootHTML(m){var r=m.root_request;if(!r)return'';var H=hostName(r.host||'vultr');var st={pending:'',queued:'已批准，等 '+H+' 的 root 执行器来领…',running:'正在 '+H+' 上以 root 执行…',done:'执行完了，结果在下面',failed:'执行失败，结果在下面',rejected:'你没批准，没执行'}[r.status]||r.status;
  return'<div class="root-card" data-msg="'+esc(m.id)+'" data-sha="'+esc(r.sha256)+'"><div class="hc-head">需要 root 执行 · <b>'+H+'</b></div>'+
  ((r.danger&&r.danger.length)?'<div class="rc-warn">注意：包含「'+esc(r.danger.join('、'))+'」</div>':'')+
  '<pre class="rc-script">'+esc(r.script)+'</pre>'+
  (r.status==='pending'?'<div class="hc-act"><button class="soft-btn" data-root="reject">不行</button><button class="primary danger" data-root="approve">批准执行</button></div>':'<div class="hc-st">'+esc(st)+'</div>')+'</div>'}
function msgHTML(m){var a=state.accounts.find(function(x){return x.id===m.account_id})||(WHO[m.account_id]?{name:WHO[m.account_id]}:null);return(m.role!=='user'?stepsHTML(m.steps,false):'')+'<div data-mid="'+qa(m.id||'')+'" class="bubble '+(m.role==='user'?(m.handoff_from?'user relay md':'user'):'assistant md'+(m.account_id==='codex'||m.account_id==='root'?' from-tool':''))+'">'+(m.role==='user'&&!m.handoff_from?userBody(m.text,m.files):md(m.text))+'<span class="meta">'+esc(a?a.name:m.account_id||'')+(m.handoff_from?' · '+esc(WHO[m.handoff_from]||'')+'转来':'')+'</span></div>'+handoffHTML(m)+rootHTML(m)}
function nearBottom(){return window.innerHeight+window.scrollY>=document.body.scrollHeight-160}
function toBottom(force){if(force||nearBottom())requestAnimationFrame(function(){window.scrollTo(0,document.body.scrollHeight)})}
function codexWaiting(){return state.messages.some(function(m){return (m.handoff&&(m.handoff.status==='codex_queued'||m.handoff.status==='codex_running'))||(m.root_request&&(m.root_request.status==='queued'||m.root_request.status==='running'))})}
function pollCodex(){clearTimeout(pollCodex.t);if(!state.session||!codexWaiting())return;pollCodex.t=setTimeout(async function(){if(document.hidden||state.busy||!state.session){pollCodex();return}
  try{var sid=state.session.id,d=await api('/api/workbench/sessions/'+encodeURIComponent(sid));if(state.session&&state.session.id===sid&&!state.busy){var before=state.messages.length;state.messages=d.messages||[];renderMessages();if(state.messages.length>before)toast('Codex 交回结果了')}}catch(e){}pollCodex()},8000)}
function renderMessages(){setTimeout(prefetchDev,300);
  pollCodex();var box=$('messages');box.innerHTML=state.messages.length?state.messages.map(msgHTML).join(''):'<div class="empty">这个窗口刚刚打开。项目资料会留在这里，换账号时由交接摘要交接。</div>';enhanceStacks(box);toBottom(true);if(state.jump)hsLand()
}

async function bootstrap(){
  var d=await api('/api/workbench/bootstrap');state.accounts=d.accounts||[];state.projects=d.projects||[];state.sessions=d.sessions||[];state.profiles=d.profiles||[];state.files=d.files||{};state.limits=d.limits||{};state.collaboration=d.collaboration||{};if(d.members&&d.members.length){state.members=d.members;state.hosts=d.hosts||{}}state.devSlots=d.dev_slots||[];if(d.wallpaper&&typeof paintWallUrl==='function')paintWallUrl(d.wallpaper);var cl=$('customLinks');if(cl&&(d.links||[]).length){cl.innerHTML=d.links.map(function(l){return'<a href="'+qa(l.href)+'">'+esc(l.label)+'</a>'}).join('');cl.hidden=false}rebuildWho();
  var p=pref();var live=state.projects.filter(function(x){return!x.archived});state.projectId=live.some(function(x){return x.id===p.projectId})?p.projectId:((live[0]||{}).id||null);
  renderAccounts();renderProfiles();if(p.model)$('modelSelect').value=p.model;if(p.effort)$('effortSelect').value=p.effort;renderProject();
}

async function createProject(ev){ev.preventDefault();var fd=new FormData(ev.target),body={name:fd.get('name'),git_remote:fd.get('git_remote'),branch:fd.get('branch')};try{var d=await api('/api/workbench/projects',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});state.projects.push(d.project);state.files[d.project.id]=[];state.projectId=d.project.id;renderProject();savePref();openVeil('projectVeil',false);ev.target.reset();toast('项目建好了')}catch(e){toast(e.message)}}
// Profile 管理：列表里看每个的说明，点「编辑」改名字和提示词（内置的也能改、能恢复默认），自己写的能删
function renderProfileList(){var cur=$('profileSelect').value;$('profileList').innerHTML=state.profiles.map(function(x){return'<div class="profile-item'+(x.id===cur?' on':'')+'"><div><b>'+esc(x.name)+(x.builtin?'<i>内置</i>':'')+'</b><small>'+esc(x.preview||'（没有额外说明）')+'</small></div><div class="row-acts"><button class="row-act" data-pf-edit="'+qa(x.id)+'">编辑</button><button class="row-act" data-pf-del="'+qa(x.id)+'">删除</button></div></div>'}).join('')}
function profileFormMode(row){state.profileEdit=row||null;var f=$('profileForm');f.reset();$('profileFormTitle').textContent=row?'编辑「'+row.name+'」':'新建 PROFILE';if(row){f.elements['name'].value=row.name||'';f.elements['prompt'].value=row.prompt||''}$('profileReset').hidden=!(row&&row.builtin);$('profileCancel').hidden=!row;$('profileSave').textContent=row?'保存修改':'新建'}
function openProfiles(){profileFormMode(null);renderProfileList();openVeil('profileVeil',true)}
function putProfile(row){var i=state.profiles.findIndex(function(x){return x.id===row.id});var pub={};Object.keys(row).forEach(function(k){if(k!=='prompt')pub[k]=row[k]});if(i>=0)state.profiles[i]=pub;else state.profiles.push(pub);var keep=$('profileSelect').value;renderProfiles();if(state.profiles.some(function(x){return x.id===keep}))$('profileSelect').value=keep;renderProfileList()}
async function createProfile(ev){ev.preventDefault();var f=ev.target,body={name:f.elements['name'].value,prompt:f.elements['prompt'].value},ed=state.profileEdit;
  try{if(ed){var d=await api('/api/workbench/profiles/'+encodeURIComponent(ed.id)+'/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});putProfile(d.profile);profileFormMode(null);toast('改好了，下一轮就用新的')}
    else{var d2=await api('/api/workbench/profiles',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});putProfile(d2.profile);$('profileSelect').value=d2.profile.id;savePref();renderProfileList();profileFormMode(null);toast('新 Profile 建好了，已选上')}}catch(e){toast(e.message)}}
$('profileVeil').addEventListener('click',async function(e){var b=e.target.closest('[data-pf-edit],[data-pf-del]');
  if(e.target.id==='profileCancel'){profileFormMode(null);return}
  if(e.target.id==='profileReset'&&state.profileEdit){if(!confirm('把「'+state.profileEdit.name+'」恢复成默认的说明？'))return;try{var r=await api('/api/workbench/profiles/'+encodeURIComponent(state.profileEdit.id)+'/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({reset:true})});putProfile(r.profile);profileFormMode(r.profile);toast('已恢复默认')}catch(err){toast(err.message)}return}
  if(!b)return;
  if(b.dataset.pfEdit){try{var g=await api('/api/workbench/profiles/'+encodeURIComponent(b.dataset.pfEdit));profileFormMode(g.profile);$('profileForm').scrollIntoView({behavior:'smooth',block:'start'})}catch(err){toast(err.message)}return}
  var id=b.dataset.pfDel,row=state.profiles.find(function(x){return x.id===id});if(!row||!confirm('删掉「'+row.name+'」？'+(row.builtin?'（内置的会藏起来）':'用它的窗口会改用别的 Profile。')))return;
  try{await api('/api/workbench/profiles/'+encodeURIComponent(id)+'/delete',{method:'POST'});state.profiles=state.profiles.filter(function(x){return x.id!==id});renderProfiles();renderProfileList();if(state.profileEdit&&state.profileEdit.id===id)profileFormMode(null);toast('删掉了')}catch(err){toast(err.message)}});

function chooseFiles(files,target){var arr=Array.from(files||[]),bad=arr.find(function(f){return f.size>MAX_FILE});if(bad){toast(bad.name+' 超过 200 MB');return}state.pending[target]=state.pending[target].concat(arr);renderFileChips(target)}
async function uploadPending(target){var p=currentProject();if(!p)throw new Error('先建立一个项目');var rows=[];for(var f of state.pending[target]){var fd=new FormData();fd.append('project_id',p.id);fd.append('file',f);var d=await api('/api/workbench/uploads',{method:'POST',body:fd});rows.push(d.file);state.files[p.id]=state.files[p.id]||[];state.files[p.id].push(d.file)}state.pending[target]=[];renderDrawerFiles();renderFileChips(target);return rows.map(function(x){return x.id})}

async function startWindow(){
  if(state.busy)return;var p=currentProject(),text=$('newTask').value.trim(),a=currentAccount();if(!p){openVeil('projectVeil',true);return}if(!text){toast('先写下要做什么');return}if(!a||a.status!=='connected'){toast('这个账号还没接好');return}
  $('startBtn').disabled=true;var ids=Array.from(state.selected.new);
  try{var d=await api('/api/workbench/sessions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({project_id:p.id,account_id:a.id,title:text.slice(0,38),model:$('modelSelect').value,effort:$('effortSelect').value,profile_id:$('profileSelect').value})});state.sessions.unshift(d.session);$('newTask').value='';state.selected.new.clear();state.pending.chat=state.pending.new;state.pending.new=[];renderFileChips('new');renderSessions();await openSession(d.session.id);$('chatInput').value=text;fitInput();state.selected.chat=new Set(ids);renderFileChips('chat');sendCurrent()}catch(e){toast(e.message)}finally{$('startBtn').disabled=false}
}
async function openSession(id){try{var d=await api('/api/workbench/sessions/'+encodeURIComponent(id));stopLive();state.session=d.session;state.messages=d.messages||[];$('homeView').hidden=true;$('chatView').hidden=false;document.body.classList.add('in-chat');$('chatTitle').textContent=d.session.title;updateChatMeta();renderMessages();renderFileChips('chat');if(d.active_task){startLive();attachTask(d.active_task.id)}else setStatus('准备好了')}catch(e){toast(e.message)}}
function closeSession(){stopLive();state.session=null;state.messages=[];$('chatView').hidden=true;$('homeView').hidden=false;document.body.classList.remove('in-chat');renderSessions();window.scrollTo(0,0)}
function updateChatMeta(){if(!state.session)return;var a=currentAccount();$('chatMeta').textContent=(currentProject()?currentProject().name:'')+' · '+(a?a.name:'')+' · '+$('modelSelect').value+' · '+$('effortSelect').selectedOptions[0].textContent}

function setStatus(t){$('streamStatus').textContent=t}
function startLive(){
  stopLive();var box=$('messages');var empty=box.querySelector('.empty');if(empty)empty.remove();
  var wrap=document.createElement('div');wrap.className='live';
  var steps=document.createElement('div');steps.className='live-steps';
  var bubble=document.createElement('div');bubble.className='bubble assistant pending';bubble.textContent='准备中…';
  wrap.appendChild(steps);wrap.appendChild(bubble);box.appendChild(wrap);
  state.live={wrap:wrap,steps:steps,bubble:bubble,text:'',think:null,dirty:false,stepMap:{},seq:0,taskId:null,reader:null,done:false,retry:0};
  state.busy=true;document.body.classList.add('streaming');toBottom(true);
}
function stopLive(){var L=state.live;if(L){L.done=true;try{L.reader&&L.reader.cancel()}catch(e){}}state.live=null;state.busy=false;document.body.classList.remove('streaming');$('sendBtn').classList.remove('stopping')}
function flushText(){var L=state.live;if(!L||!L.dirty)return;L.dirty=false;L.bubble.classList.remove('pending');L.bubble.classList.add('md');L.bubble.innerHTML=md(L.text);enhanceStacks(L.wrap);toBottom()}
function onTaskEvent(ev){
  var L=state.live;if(!L)return;if(ev.seq)L.seq=ev.seq;
  if(ev.type==='status'){setStatus(ev.text);if(!L.text)L.bubble.textContent=ev.text}
  else if(ev.type==='text'){L.think=null;L.text+=ev.text||'';if(!L.dirty){L.dirty=true;requestAnimationFrame(flushText)}setStatus('正在写…')}
  else if(ev.type==='thinking'){
    if(!L.think){var tw=document.createElement('div');tw.innerHTML=noteHTML({kind:'thinking',text:''});L.think=tw.firstChild;L.steps.appendChild(L.think)}
    var tb=L.think.querySelector('.think-body');tb.textContent+=ev.text||'';setStatus('正在思考…')}
  else if(ev.type==='tool_use'||ev.type==='tool_input'||ev.type==='tool_result'){
    var id=ev.id||('s'+ev.seq),s=L.stepMap[id];
    if(!s){L.think=null;
      if(L.text.trim()){var nw=document.createElement('div');nw.innerHTML=noteHTML({kind:'note',text:L.text});L.steps.appendChild(nw.firstChild);L.text='';L.dirty=false;L.bubble.classList.remove('md');L.bubble.classList.add('pending');L.bubble.textContent='…'}
      s=L.stepMap[id]={id:id,tool:ev.tool||'',input:'',output:'',is_error:false};var el=document.createElement('div');el.innerHTML=stepHTML(s);s.el=el.firstChild;L.steps.appendChild(s.el)}
    if(ev.tool)s.tool=ev.tool;if(ev.type==='tool_input')s.input=ev.input||'';if(ev.type==='tool_result'){s.output=ev.output||'（无输出）';s.is_error=!!ev.is_error;s.done=true}
    var open=s.el.open,tmp=document.createElement('div');tmp.innerHTML=stepHTML(s);var n=tmp.firstChild;n.open=open;L.steps.replaceChild(n,s.el);s.el=n;
    setStatus('⌘ '+stepTitle(s));toBottom()}
  else if(ev.type==='notes_updated'){toast('「'+(ev.by||'他')+'」更新了项目须知');api('/api/workbench/bootstrap').then(function(d){state.projects=d.projects||state.projects}).catch(function(){})}
  else if(ev.type==='saved'&&ev.message){state.messages.push(ev.message)}
  else if(ev.type==='stopped'){setStatus('已暂停')}
  else if(ev.type==='error'){toast(ev.text||'工作中断');setStatus(ev.text||'工作中断')}
  else if(ev.type==='done'){finishLive(ev.status)}
}
function finishLive(status){
  var L=state.live;if(!L)return;L.done=true;flushText();
  var last=state.messages[state.messages.length-1];
  if(last&&last.role==='assistant'){var tmp=document.createElement('div');tmp.innerHTML=msgHTML(last);L.wrap.replaceWith.apply(L.wrap,Array.from(tmp.childNodes));enhanceStacks($('messages'))}
  state.live=null;state.busy=false;document.body.classList.remove('streaming');
  if(state.session)state.session.updated_ms=Date.now();$('sendBtn').classList.remove('stopping');setStatus(status==='ok'?'完成':status==='stopped'?'已暂停，可以接着说':'中断了，可以接着说');setTimeout(function(){if(!state.busy)setStatus('准备好了')},2500);renderDrawerFiles();updateChatMeta();toBottom();
}
async function attachTask(taskId){
  var L=state.live;if(!L)return;L.taskId=taskId;if(L.stopWanted){L.stopping=false;stopCurrent()}
  while(state.live===L&&!L.done){
    if(document.hidden){await new Promise(function(r){L.wake=r});continue}  // 后台时不连，回到前台再接
    try{
      var r=await fetch('/api/workbench/tasks/'+encodeURIComponent(taskId)+'/events?after='+L.seq,{cache:'no-store'});
      if(r.status===404){var d=await api('/api/workbench/sessions/'+encodeURIComponent(state.session.id));state.messages=d.messages||[];L.done=true;state.live=null;state.busy=false;document.body.classList.remove('streaming');renderMessages();setStatus('已从保存的记录恢复');return}
      if(!r.ok)throw new Error('HTTP '+r.status);
      L.retry=0;setStatus(L.seq?'已接上，继续…':'正在工作…');
      var reader=L.reader=r.body.getReader(),dec=new TextDecoder(),buf='';
      while(true){var part=await reader.read();if(part.done)break;buf+=dec.decode(part.value,{stream:true});var chunks=buf.split('\n\n');buf=chunks.pop();
        for(var raw of chunks){var line=raw.split('\n').filter(function(x){return x.startsWith('data:')}).join('');if(!line)continue;var ev;try{ev=JSON.parse(line.slice(5).trim())}catch(e){continue}onTaskEvent(ev);if(L.done)return}}
    }catch(e){if(L.done||state.live!==L)return}
    if(L.done||state.live!==L)return;
    L.retry=Math.min(L.retry+1,6);setStatus('连接断了，'+L.retry+' 秒后自动接上（活在后台照做）');await new Promise(function(r){setTimeout(r,L.retry*1000)});
  }
}
document.addEventListener('visibilitychange',function(){var L=state.live;if(!document.hidden&&L&&L.wake){var w=L.wake;L.wake=null;w()}if(document.hidden&&L&&L.reader){try{L.reader.cancel()}catch(e){}}});

async function stopCurrent(){var L=state.live;if(!L||L.done)return;if(L.stopping)return;L.stopping=true;setStatus('正在暂停…');$('sendBtn').classList.add('stopping');
  if(!L.taskId){L.stopWanted=true;return}  // 还没拿到任务号：拿到后马上停
  try{await api('/api/workbench/tasks/'+encodeURIComponent(L.taskId)+'/cancel',{method:'POST'})}catch(e){L.stopping=false;$('sendBtn').classList.remove('stopping');toast('暂停失败：'+e.message)}}
function mentionMatch(t){t=String(t||'');if(t.charAt(0)!=='@')return null;var low=t.toLowerCase(),best=null;
  state.members.forEach(function(m){[m.name,m.id].concat(m.aliases||[]).forEach(function(k){k=String(k||'');if(!k)return;var kl=k.toLowerCase();
    if(low.indexOf('@'+kl)!==0)return;var nx=t.charAt(1+k.length);if(/^[\x00-\x7f]+$/.test(k)&&nx&&!/[\s，,：:]/.test(nx))return;
    if(!best||k.length>best.len)best={m:m,len:k.length}})});return best}
function mentionTarget(t){var b=mentionMatch(t);return b?(b.m.kind==='codex'?'codex':b.m.id):null}
function stripMention(t){var b=mentionMatch(t);return b?(t.slice(1+b.len).replace(/^[\s，,：:]+/,'')||t):t}
async function sendToCodex(text){
  if(state.pending.chat.length||state.selected.chat.size){toast('@Codex 暂时不带文件，先只发文字');return}
  var box=$('messages'),empty=box.querySelector('.empty');if(empty)empty.remove();
  var mine=document.createElement('div');mine.className='bubble user';mine.innerHTML=userBody(text);box.appendChild(mine);toBottom(true);
  $('chatInput').value='';fitInput();
  try{var d=await api('/api/workbench/sessions/'+encodeURIComponent(state.session.id)+'/codex',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:text})});
    state.messages.push(d.message);renderMessages();toast(d.note||'已交给 Codex')}
  catch(e){mine.remove();$('chatInput').value=text;fitInput();toast(e.message)}
}
async function sendCurrent(){
  if(!state.session||state.busy)return;var text=$('chatInput').value.trim(),a=currentAccount();if(!text)return;hideMention();
  var mt=mentionTarget(text);if(mt==='codex'){sendToCodex(text);return}
  if(mt){a=state.accounts.find(function(x){return x.id===mt})||a;text=stripMention(text)}
  if(!a||a.status!=='connected'){toast((mt?'「'+(a&&a.name||mt)+'」':'所选账号')+'当前不可用');return}
  var oldAccount=state.session.selected_account||state.session.account_id;if(oldAccount&&oldAccount!==a.id){$('handoffNote').hidden=false;setTimeout(function(){$('handoffNote').hidden=true},6000)}
  // 先在页面上显示用户的话和「准备中」，不等服务器
  var box=$('messages'),empty=box.querySelector('.empty');if(empty)empty.remove();
  var mine=document.createElement('div');mine.className='bubble user';mine.innerHTML=userBody(text);box.appendChild(mine);
  $('chatInput').value='';fitInput();startLive();
  try{
    if(state.pending.chat.length)setStatus('上传文件…');
    var uploaded=await uploadPending('chat'),fileIds=Array.from(state.selected.chat).concat(uploaded);state.selected.chat.clear();renderFileChips('chat');
    var d=await api('/api/workbench/sessions/'+encodeURIComponent(state.session.id)+'/messages',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({account_id:a.id,text:text,file_ids:fileIds,model:$('modelSelect').value,effort:$('effortSelect').value,profile_id:$('profileSelect').value})});
    state.messages.push(d.message);state.session.selected_account=a.id;if(fileIds.length)mine.innerHTML=userBody(text,fileIds);
    attachTask(d.task_id);
  }catch(e){stopLive();mine.remove();$('chatInput').value=text;fitInput();toast(e.message);setStatus(e.message);renderMessages()}
}

async function showProjectStatus(){var p=currentProject(),a=currentAccount();if(!p||!a){toast('先选择项目和账号');return}openVeil('statusVeil',true);$('statusAccount').textContent=a.name+' · '+p.name;$('gitStatus').textContent='读取中…';$('artifactFiles').innerHTML='<div class="empty">正在读取施工空间…</div>';try{var d=await api('/api/workbench/projects/'+encodeURIComponent(p.id)+'/status?account_id='+encodeURIComponent(a.id));$('gitStatus').textContent=d.git||'工作区干净，或这是文件项目';$('artifactFiles').innerHTML=(d.files||[]).length?(d.files||[]).slice(0,120).map(function(f){var url='/api/workbench/projects/'+encodeURIComponent(p.id)+'/artifact?account_id='+encodeURIComponent(a.id)+'&path='+encodeURIComponent(f.path);return'<a class="drawer-file artifact-link" href="'+url+'" data-preview-path="'+esc(f.path)+'"><div class="df-main"><b>'+esc(f.path)+'</b><small>'+fmtBytes(f.size)+' · '+ago(f.mtime)+'</small></div>'+(state.manageArtifacts?'<button class="x-del" data-delete-artifact="'+esc(f.path)+'" aria-label="删除">×</button>':'')+'</a>'}).join(''):'<div class="empty">还没有可展示的项目文件</div>'}catch(e){$('gitStatus').textContent=e.message;$('artifactFiles').innerHTML='<div class="empty">这个账号的 bridge 暂时读不到项目</div>'}}

var codexDraft=null;
function openCodexDraft(){
  if(!state.session){toast('先打开一个工作窗口，才能整理协作任务');return}
  codexDraft=null;
  $('codexObjective').value='';
  $('codexObjective').readOnly=false;
  $('codexSave').hidden=false;
  $('codexSave').disabled=false;
  $('codexApprove').disabled=false;
  $('codexReview').hidden=true;
  $('codexDispatch').hidden=true;
  openVeil('controlVeil',false);
  openVeil('codexVeil',true);
}
async function saveCodexDraft(ev){
  ev.preventDefault();
  if(!state.session || codexDraft || $('codexSave').disabled)return;
  $('codexSave').disabled=true;
  try{
    var d=await api('/api/workbench/collaboration/drafts',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({session_id:state.session.id,objective:$('codexObjective').value.trim(),file_ids:[]})
    });
    codexDraft=d.draft;
    $('codexObjective').value=d.draft.objective;
    $('codexObjective').readOnly=true;
    $('codexSave').hidden=true;
    $('codexPreview').textContent=d.draft.objective;
    $('codexReview').hidden=false;
  }catch(e){toast(e.message)}
  finally{$('codexSave').disabled=false}
}
$('codexApprove').onclick=async function(){
  if(!codexDraft || this.disabled)return;
  this.disabled=true;
  try{
    var d=await api('/api/workbench/collaboration/drafts/'+encodeURIComponent(codexDraft.id)+'/approve',{method:'POST'});
    toast(d.message);
    if(d.dispatch_available){
      $('codexDispatch').hidden=false;
      $('codexDispatch').disabled=false;
    }else openVeil('codexVeil',false);
  }catch(e){toast(e.message);this.disabled=false}
};
$('codexDispatch').onclick=async function(){
  if(!codexDraft || this.disabled)return;
  this.disabled=true;
  var path='/api/workbench/collaboration/drafts/'+encodeURIComponent(codexDraft.id);
  try{
    await api(path+'/dispatch',{method:'POST'});
    $('codexPreview').textContent='已投递，只读执行中…';
    for(var i=0;i<90;i++){
      await new Promise(function(resolve){setTimeout(resolve,2000)});
      var job=await api(path);
      if(job.status==='completed' || job.status==='failed'){
        $('codexPreview').textContent=job.output||(job.status==='failed'?'Codex 执行失败':'Codex 已完成');
        return;
      }
    }
    $('codexPreview').textContent='Codex 仍在执行';
  }catch(e){toast(e.message);this.disabled=false}
};

async function deleteFile(id){var p=currentProject(),f=(state.files[state.projectId]||[]).find(function(x){return x.id===id});if(!f)return;if(!confirm('删掉「'+f.name+'」？删了就找不回来了。'))return;
  try{await api('/api/workbench/files/'+encodeURIComponent(id)+'/delete',{method:'POST'});state.files[state.projectId]=(state.files[state.projectId]||[]).filter(function(x){return x.id!==id});state.selected.new.delete(id);state.selected.chat.delete(id);renderDrawerFiles();renderFileChips('new');renderFileChips('chat');toast('已删除')}catch(e){toast(e.message)}}
async function deleteArtifact(path){var p=currentProject(),a=currentAccount();if(!p||!a)return;if(!confirm('删掉「'+path+'」？删了就找不回来了。'))return;
  try{await api('/api/workbench/projects/'+encodeURIComponent(p.id)+'/artifact/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({account_id:a.id,path:path})});toast('已删除');showProjectStatus()}catch(e){toast(e.message)}}
function notesMode(edit){$('notesText').hidden=!edit;$('notesView').hidden=edit;$('notesSave').hidden=!edit;$('notesEdit').textContent=edit?'取消':'编辑';if(edit)$('notesText').focus()}
function openNotes(){var p=currentProject();if(!p){toast('先建立一个项目');return}$('notesText').value=p.notes||'';$('notesView').innerHTML=(p.notes||'').trim()?md(p.notes):'<div class="empty">还没有须知。点「编辑」写，或者让号在干活时帮你记。</div>';notesMode(false);$('notesMeta').textContent=p.name+' · '+(p.notes_by?('最后由「'+p.notes_by+'」更新 · '+ago(p.notes_ms)+'前'):'号A号B干活前都会先读');$('notesHint').textContent=(p.notes||'').length+' 字';openVeil('notesVeil',true)}
async function saveNotes(){var p=currentProject();if(!p)return;$('notesSave').disabled=true;try{var d=await api('/api/workbench/projects/'+encodeURIComponent(p.id)+'/notes',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({notes:$('notesText').value})});Object.assign(p,d.project);toast('须知已保存，两个号下次干活都会读');openNotes()}catch(e){toast(e.message)}finally{$('notesSave').disabled=false}}
async function decideHandoff(mid,decision,btn){if(!state.session)return;if(state.busy){toast('这个窗口还有一条在做，等它做完');return}
  btn.disabled=true;try{var d=await api('/api/workbench/sessions/'+encodeURIComponent(state.session.id)+'/handoffs/'+encodeURIComponent(mid),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({decision:decision,model:$('modelSelect').value,effort:$('effortSelect').value,profile_id:$('profileSelect').value})});
    var m=state.messages.find(function(x){return x.id===mid});if(m&&m.handoff)m.handoff.status=d.status||(decision==='approve'?'approved':'rejected');
    if(d.task_id){state.messages.push(d.message);renderMessages();startLive();attachTask(d.task_id)}else{renderMessages();if(d.message)toast(d.message)}
  }catch(e){toast(e.message);btn.disabled=false}}
function artifactUrl(path,inline){var p=currentProject(),a=currentAccount();return'/api/workbench/projects/'+encodeURIComponent(p?p.id:'')+'/artifact?account_id='+encodeURIComponent(a?a.id:'')+'&path='+encodeURIComponent(path)+(inline?'&inline=1':'')}
function projRel(abs){var p=currentProject();if(!p||!abs)return null;abs=String(abs);var key='/projects/'+p.id+'/',i=abs.indexOf(key);if(i<0)return null;var rel=abs.slice(i+key.length);if(p.kind==='git'&&rel.indexOf('repo/')===0)rel=rel.slice(5);return rel||null}  // 仓库外的文件（preview/ 等）按项目文件夹相对路径给，bridge 会在仓库找不到时去项目文件夹找
var PV={img:/\.(png|jpe?g|gif|webp|svg|ico|bmp)$/i,pdf:/\.pdf$/i,md:/\.(md|markdown)$/i,html:/\.html?$/i,text:/\.(txt|css|js|mjs|cjs|json|py|sh|ts|tsx|jsx|ya?ml|csv|xml|log|toml|ini|sql|go|rs|java|c|h|cpp|swift|kt|vue|svelte|env\.example)$/i};
async function openPreview(path){
  if(!currentProject()||!currentAccount()){toast('先选择项目和账号');return}
  var body=$('pvBody'),tog=$('pvToggle');$('pvTitle').textContent=path.split('/').pop();$('pvMeta').textContent=path;$('pvDownload').href=artifactUrl(path,false);tog.hidden=true;tog.onclick=null;
  body.innerHTML='<div class="empty">正在打开…</div>';openVeil('previewVeil',true);
  try{
    if(PV.img.test(path)){body.innerHTML='<img class="pv-img" alt="" src="'+esc(artifactUrl(path,true))+'">';return}
    if(PV.pdf.test(path)){body.innerHTML='<iframe class="pv-frame" src="'+esc(artifactUrl(path,true))+'"></iframe>';return}
    if(PV.html.test(path)){
      var d=await api('/api/workbench/projects/'+encodeURIComponent(currentProject().id)+'/preview-html?account_id='+encodeURIComponent(currentAccount().id)+'&path='+encodeURIComponent(path));
      var fr=document.createElement('iframe');fr.className='pv-frame';fr.setAttribute('sandbox','allow-scripts allow-forms allow-popups allow-modals');fr.srcdoc=d.html;
      body.innerHTML='';body.appendChild(fr);if(d.skipped&&d.skipped.length)$('pvMeta').textContent=path+' · 有 '+d.skipped.length+' 个引用的文件没带进来';
      var src=false;tog.hidden=false;tog.textContent='看源码';tog.onclick=function(){src=!src;tog.textContent=src?'看效果':'看源码';body.innerHTML='';if(src){var pre=document.createElement('pre');pre.className='pv-pre';pre.textContent=d.html;body.appendChild(pre)}else body.appendChild(fr)};return}
    if(PV.md.test(path)||PV.text.test(path)){
      var r=await fetch(artifactUrl(path,true),{cache:'no-store'});if(!r.ok)throw new Error('打不开（HTTP '+r.status+'）');var txt=await r.text();var cut=txt.length>800000;if(cut)txt=txt.slice(0,800000);
      if(PV.md.test(path)){body.innerHTML='<div class="bubble assistant md pv-md">'+md(txt)+'</div>'}else{var pre=document.createElement('pre');pre.className='pv-pre';pre.textContent=txt;body.innerHTML='';body.appendChild(pre)}
      if(cut)$('pvMeta').textContent=path+' · 太长，只显示前 80 万字';return}
    body.innerHTML='<div class="empty">这种格式不能直接预览，点右上角「下载」。</div>';
  }catch(e){body.innerHTML='<div class="empty">'+esc(e.message)+'</div>'}
}
var DEP={head:'',polling:false};
// 手机上从桌面图标打开时没有刷新键：回到前台、每 3 分钟各看一次有没有新版；顶栏 ↻ 直接重新载入
var _dpAt=0;function checkDeploySoon(){if(Date.now()-_dpAt<30000)return;_dpAt=Date.now();checkDeploy()}
document.addEventListener('visibilitychange',function(){if(!document.hidden)checkDeploySoon()});
setInterval(function(){if(!document.hidden)checkDeploySoon()},180000);
async function checkDeploy(){try{var d=await api('/api/workbench/deploy');DEP.head=d.head;var bar=$('deployBar'),n=(d.pending||[]).length,run=d.current&&d.current.status==='running';
  bar.hidden=!(n||run);bar.textContent=run?'正在部署更新…':'工作台有 '+n+' 个更新 · 点这里部署';return d}catch(e){return null}}
function renderDeploy(d){var list=$('deployList'),log=$('deployLog'),go=$('deployGo');var items=d.pending||[];
  list.innerHTML=items.length?items.map(function(x){return'<div class="deploy-item"><code>'+esc(x.id)+'</code> '+esc(x.title)+'</div>'}).join(''):'<div class="empty">已经是最新，没有要部署的。</div>';
  $('deployMeta').textContent='现在装着 '+(d.deployed?d.deployed.slice(0,7):'（未记录）')+' · 仓库最新 '+(d.head||'').slice(0,7);
  var st=d.current&&d.current.status;go.disabled=!items.length||st==='running';go.textContent=st==='running'?'部署中…':'部署';
  if(d.log_tail&&(st==='running'||st==='failed')){log.hidden=false;log.textContent=d.log_tail}else log.hidden=true;
  $('deployHint').textContent=st==='failed'?'上次部署失败了，日志在上面；可以把日志发给号':'部署时测试站会断几秒，页面会自己等它装好'}
async function openDeploy(){var d=await checkDeploy();if(!d){toast('读不到部署信息');return}renderDeploy(d);openVeil('deployVeil',true);if(d.current&&d.current.status==='running')pollDeploy()}
async function startDeploy(){if(!confirm('现在部署这些更新？测试站会断几秒。'))return;$('deployGo').disabled=true;
  try{await api('/api/workbench/deploy',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({head:DEP.head})});toast('开始部署…');pollDeploy()}catch(e){toast(e.message);$('deployGo').disabled=false;openDeploy()}}
function pollDeploy(){if(DEP.polling)return;DEP.polling=true;var tries=0;(async function loop(){tries++;var d=null;try{d=await api('/api/workbench/deploy')}catch(e){}
  if(d){renderDeploy(d);var st=d.current&&d.current.status;if(st==='ok'){DEP.polling=false;toast('部署好了，正在刷新');setTimeout(function(){location.reload()},1200);return}if(st==='failed'){DEP.polling=false;toast('部署失败，看日志');return}}
  if(tries>200){DEP.polling=false;toast('等太久了，刷新看看');return}setTimeout(loop,3000)})()}
async function decideRoot(card,decision,btn){if(!state.session)return;var mid=card.dataset.msg,sha=card.dataset.sha;
  var _h=(card&&card.querySelector('.hc-head b'))?card.querySelector('.hc-head b').textContent:'这台机器';if(decision==='approve'&&!confirm('确定让 '+_h+' 以 root 原样执行卡片上的命令？'))return;btn.disabled=true;
  try{var d=await api('/api/workbench/sessions/'+encodeURIComponent(state.session.id)+'/root/'+encodeURIComponent(mid),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({decision:decision,sha256:sha})});
    var m=state.messages.find(function(x){return x.id===mid});if(m&&m.root_request)m.root_request.status=d.status;renderMessages();toast(decision==='approve'?'已批准，等 root 执行器来领':'已拒绝')}catch(e){toast(e.message);btn.disabled=false}}
var _titleLong=false,_titleT=null;
(function(){var t=$('chatTitle');function start(){_titleLong=false;clearTimeout(_titleT);_titleT=setTimeout(function(){_titleLong=true;if(state.session)renameSession(state.session.id)},550)}function stop(){clearTimeout(_titleT)}
  t.addEventListener('touchstart',start,{passive:true});t.addEventListener('touchend',stop);t.addEventListener('touchmove',stop,{passive:true});t.addEventListener('mousedown',start);t.addEventListener('mouseup',stop);t.addEventListener('mouseleave',stop);
  t.addEventListener('contextmenu',function(e){e.preventDefault()})})();
async function renameSession(id){var s=state.sessions.find(function(x){return x.id===id})||(state.session&&state.session.id===id?state.session:null);var t=prompt('给这个窗口改个名字',s?s.title:'');if(t==null||!t.trim()||(s&&t.trim()===s.title))return;
  try{var d=await api('/api/workbench/sessions/'+encodeURIComponent(id)+'/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:t})});var i=state.sessions.findIndex(function(x){return x.id===id});if(i>=0)state.sessions[i]=d.session;if(state.session&&state.session.id===id){state.session.title=d.session.title;$('chatTitle').textContent=d.session.title}renderSessions();toast('改好了')}catch(e){toast(e.message)}}
function openProjectForm(edit){var f=$('projectForm'),p=edit?currentProject():null;if(edit&&!p){toast('还没有项目');return}state.projectEdit=!!p;
  $('projectVeilTitle').textContent=p?'项目设置':'新项目';$('projectVeilSub').textContent=p?'改名字、仓库、分支。项目里的文件和窗口都不受影响':'公司项目、主站 Debug 都可以分开';$('projectSubmit').textContent=p?'保存':'建立项目';
  f.name.value=p?p.name:'';f.git_remote.value=p?(p.git_remote||''):'';f.branch.value=p?(p.branch||'main'):'main';$('projectEditHint').hidden=!(p&&p.kind==='git');openVeil('projectVeil',true)}
async function saveProject(ev){ev.preventDefault();var fd=new FormData(ev.target),id=state.projectId,body={name:fd.get('name'),git_remote:fd.get('git_remote'),branch:fd.get('branch')};
  try{var d=await api('/api/workbench/projects/'+encodeURIComponent(id)+'/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});var i=state.projects.findIndex(function(x){return x.id===id});if(i>=0)state.projects[i]=d.project;renderProject();openVeil('projectVeil',false);toast('项目设置存好了')}catch(e){toast(e.message)}}
async function archiveSession(id,on){try{var d=await api('/api/workbench/sessions/'+encodeURIComponent(id)+'/archive',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({archived:on})});var i=state.sessions.findIndex(function(s){return s.id===id});if(i>=0)state.sessions[i]=d.session;renderSessions();toast(on?'已收起，可在下面「看收起的窗口」找回':'已找回')}catch(e){toast(e.message)}}
async function archiveProject(){var p=currentProject();if(!p)return;if(!confirm('把项目「'+p.name+'」收起来？数据不删，以后能找回。'))return;try{var d=await api('/api/workbench/projects/'+encodeURIComponent(p.id)+'/archive',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({archived:true})});p.archived=true;var next=state.projects.find(function(x){return!x.archived});state.projectId=next?next.id:null;savePref();renderProject();toast('项目已收起')}catch(e){toast(e.message)}}
// ---- 查找聊天记录（照聊天的做法）：搜框 + 范围 + 新→旧 + 关键词标亮；空着时按日期找；点一条跳过去闪一下 ----
var HS={scope:'',q:'',hits:[],total:0,shown:60,selDay:null,seq:0,timer:0};
function hsInChat(){return !!(state.session&&!$('chatView').hidden)}
function hsScopes(){var a=[];if(hsInChat())a.push(['session','这个窗口']);if(state.projectId)a.push(['project','这个项目']);a.push(['all','全部']);return a}
function hsParams(){var p='scope='+HS.scope;if(HS.scope==='project')p+='&project_id='+encodeURIComponent(state.projectId||'');if(HS.scope==='session')p+='&session_id='+encodeURIComponent(state.session?state.session.id:'');return p}
function hsPad(n){return n<10?'0'+n:''+n}
function hsDayKey(ms){var d=new Date(ms);return d.getFullYear()+'-'+hsPad(d.getMonth()+1)+'-'+hsPad(d.getDate())}
function hsHM(ms){var d=new Date(ms);return hsPad(d.getHours())+':'+hsPad(d.getMinutes())}
function hsWhen(ms){if(!ms)return'';var d=new Date(ms),now=new Date(),hm=hsHM(ms);if(d.toDateString()===now.toDateString())return hm;if(d.getFullYear()===now.getFullYear())return(d.getMonth()+1)+'月'+d.getDate()+'日 '+hm;return d.getFullYear()+'年'+(d.getMonth()+1)+'月'+d.getDate()+'日'}
function hsWho(h){return h.role==='user'?'你':(WHO[h.account_id]||h.account_id||'号')}
function hsRowHTML(h){var where=HS.scope==='session'?'':(HS.scope==='all'&&h.project?h.project+' · ':'')+h.title;
  return'<button class="hs-row" data-hs-sid="'+qa(h.sid)+'" data-hs-pid="'+qa(h.pid||'')+'" data-hs-mid="'+qa(h.mid||'')+'"><div class="hs-meta"><span class="hs-who">'+esc(hsWho(h))+(h.where?' · '+esc(h.where):'')+'</span><span class="hs-sess">'+(where?'· '+esc(where):'')+'</span><span class="hs-when">'+esc(hsWhen(h.ms))+'</span></div><div class="hs-snip">'+(h.cut?'…':'')+esc(h.before)+'<mark>'+esc(h.match)+'</mark>'+esc(h.after)+'</div></button>'}
function hsRenderResults(){var b=$('hsBody');if(!HS.hits.length){b.innerHTML='<div class="hs-empty">没找到「'+esc(HS.q)+'」\n换个词试试？</div>';return}
  b.innerHTML='<div class="hs-note">'+HS.total+' 条相关记录'+(HS.total>HS.hits.length?'（先列最近 '+HS.hits.length+' 条）':'')+'</div>'+HS.hits.slice(0,HS.shown).map(hsRowHTML).join('')+(HS.hits.length>HS.shown?'<button class="hs-more" id="hsMore">再往前看 '+Math.min(60,HS.hits.length-HS.shown)+' 条</button>':'')}
function hsRenderCalendar(days){var b=$('hsBody'),keys=Object.keys(days).sort();if(!keys.length){b.innerHTML='<div class="hs-empty">这里还没有聊天记录</div>';return}
  var total=keys.reduce(function(n,k){return n+days[k].n},0),months={},todayK=hsDayKey(Date.now()),h='<div class="hs-note">按日期找 · '+keys.length+' 天 · '+total+' 条</div>';
  keys.forEach(function(k){months[k.slice(0,7)]=1});
  Object.keys(months).sort().reverse().forEach(function(mk){var y=+mk.slice(0,4),mo=+mk.slice(5,7),lead=new Date(y,mo-1,1).getDay(),dim=new Date(y,mo,0).getDate(),list='';
    h+='<div class="hs-month"><div class="hs-mtitle">'+y+'年'+mo+'月</div><div class="hs-grid">'+'日一二三四五六'.split('').map(function(w){return'<div class="hs-wk">'+w+'</div>'}).join('');
    for(var i=0;i<lead;i++)h+='<div></div>';
    for(var dd=1;dd<=dim;dd++){var k=mk+'-'+hsPad(dd),info=days[k],cls='hs-day'+(info?' has':'')+(k===todayK?' today':'')+(k===HS.selDay?' sel':'');
      h+=info?'<button class="'+cls+'" data-hs-day="'+k+'" aria-label="'+mo+'月'+dd+'日 '+info.n+' 条">'+dd+'</button>':'<div class="'+cls+'">'+dd+'</div>';
      if(info&&k===HS.selDay)list='<div class="hs-daylist">'+info.per.map(function(p){return'<button class="hs-row" data-hs-sid="'+qa(p.sid)+'" data-hs-pid="'+qa(p.pid||'')+'" data-hs-mid="'+qa(p.mid||'')+'"><div class="hs-meta"><span class="hs-sess">'+esc(p.title)+'</span><span class="hs-when">从 '+hsHM(p.ms)+' 起 · '+p.n+' 条</span></div></button>'}).join('')+'</div>'}
    h+='</div>'+list+'</div>'});
  b.innerHTML=h}
async function hsRefresh(){var seq=++HS.seq;$('hsScope').innerHTML=hsScopes().map(function(x){return'<button class="hs-chip'+(x[0]===HS.scope?' on':'')+'" data-hs-scope="'+x[0]+'">'+x[1]+'</button>'}).join('');$('hsClear').hidden=!HS.q;
  try{if(!HS.q.trim()){var d=await api('/api/workbench/search/days?'+hsParams()+'&tz='+new Date().getTimezoneOffset());if(seq!==HS.seq)return;HS.days=d.days||{};hsRenderCalendar(HS.days);return}
    var r=await api('/api/workbench/search?'+hsParams()+'&q='+encodeURIComponent(HS.q.trim()));if(seq!==HS.seq)return;HS.hits=r.hits||[];HS.total=r.total||0;HS.shown=60;hsRenderResults();$('hsBody').scrollTop=0}
  catch(e){if(seq===HS.seq)$('hsBody').innerHTML='<div class="hs-empty">搜不了：'+esc(e.message)+'</div>'}}
function openSearch(){var sc=hsScopes();if(!sc.some(function(x){return x[0]===HS.scope}))HS.scope=sc[0][0];HS.selDay=null;var v=$('histSearch');v.classList.remove('closing');v.hidden=false;hsRefresh();var inp=$('hsQ');setTimeout(function(){try{inp.focus();inp.select()}catch(e){}},60)}
function closeSearch(){var v=$('histSearch');try{$('hsQ').blur()}catch(e){}v.classList.add('closing');setTimeout(function(){v.hidden=true;v.classList.remove('closing')},200)}
function hsJump(sid,pid,mid){closeSearch();state.jump={mid:mid,until:Date.now()+3000,flashed:false};
  if(pid&&pid!==state.projectId&&state.projects.some(function(p){return p.id===pid})){state.projectId=pid;savePref();renderProject()}
  if(hsInChat()&&state.session.id===sid)hsLand();else openSession(sid)}
// 把那条放到屏幕中间；图片晚到会撑高，所以过一会儿再对几次（用户手指一碰就停）
function hsLand(){var j=state.jump;if(!j)return;
  var center=function(){if(state.jump!==j)return;if(Date.now()>j.until){state.jump=null;return}var node=document.querySelector('[data-mid="'+(window.CSS&&CSS.escape?CSS.escape(j.mid):j.mid)+'"]');if(!node)return;
    var r=node.getBoundingClientRect(),top=window.scrollY+r.top-Math.max(70,(window.innerHeight-r.height)/2);window.scrollTo(0,Math.max(0,top));
    if(!j.flashed){j.flashed=true;node.classList.add('hs-flash');setTimeout(function(){node.classList.remove('hs-flash')},2000)}};
  [60,300,800,1400].forEach(function(t){setTimeout(center,t)})}
['touchstart','wheel'].forEach(function(ev){window.addEventListener(ev,function(e){if(state.jump&&!(e.target.closest&&e.target.closest('#histSearch')))state.jump=null},{passive:true})});
(function(){var inp=$('hsQ');
  inp.addEventListener('input',function(){HS.q=inp.value.slice(0,100);clearTimeout(HS.timer);HS.timer=setTimeout(hsRefresh,HS.q.trim()?180:0)});
  inp.addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();inp.blur()}else if(e.key==='Escape')closeSearch()});
  $('hsClear').addEventListener('click',function(e){e.preventDefault();inp.value='';HS.q='';hsRefresh();inp.focus()});
  $('hsCancel').addEventListener('click',closeSearch);
  $('searchBtn').addEventListener('click',openSearch);
  $('chatSearch').addEventListener('click',function(e){e.stopPropagation();openSearch()});
  $('histSearch').addEventListener('click',function(e){var c=e.target.closest('[data-hs-scope]');if(c){HS.scope=c.dataset.hsScope;HS.selDay=null;hsRefresh();return}
    if(e.target.id==='hsMore'){var b=$('hsBody'),y=b.scrollTop;HS.shown+=60;hsRenderResults();b.scrollTop=y;return}
    var d=e.target.closest('[data-hs-day]');if(d){var info=(HS.days||{})[d.dataset.hsDay];if(info&&info.per.length===1){hsJump(info.per[0].sid,info.per[0].pid,info.per[0].mid);return}HS.selDay=HS.selDay===d.dataset.hsDay?null:d.dataset.hsDay;hsRenderCalendar(HS.days||{});return}
    var r=e.target.closest('[data-hs-sid]');if(r)hsJump(r.dataset.hsSid,r.dataset.hsPid,r.dataset.hsMid)});
})();
// 开发预览槽（dev1~3）：票提前要好，点的那一下直接在外面的浏览器开（主站 app 里工作台在 iframe 里，
// 在 iframe 里打开会被手机当成第三方、种不上登录，还退不出来——所以绝不在原地打开）
var devTix={};
function isDevUrl(h){try{var o=new URL(h).origin;return(state.devSlots||[]).some(function(u){return new URL(u).origin===o})}catch(e){return false}}
async function devTicket(h){var c=devTix[h];if(c&&Date.now()-c.at<60000)return c.url;
  var d=await api('/api/workbench/dev-ticket',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:h})});devTix[h]={url:d.url,at:Date.now()};return d.url}
function prefetchDev(){if(document.visibilityState!=='visible'||!(state.devSlots||[]).length)return;var seen={},n=0;
  document.querySelectorAll('a[href^="http"]').forEach(function(a){if(n<6&&!seen[a.href]&&isDevUrl(a.href)){seen[a.href]=1;n++;devTicket(a.href).catch(function(){})}})}
setInterval(prefetchDev,45000);document.addEventListener('visibilitychange',prefetchDev);
['pointerdown','touchstart'].forEach(function(ev){document.addEventListener(ev,function(e){var a=e.target.closest&&e.target.closest('a[href^="http"]');if(a&&isDevUrl(a.href))devTicket(a.href).catch(function(){})},{passive:true})});
function openOutside(u){try{(window.top||window).open(u,'_blank','noopener')}catch(e){window.open(u,'_blank','noopener')}}
async function openDev(h){var c=devTix[h];if(c&&Date.now()-c.at<75000){openOutside(c.url);return}
  try{openOutside(await devTicket(h));toast('正在浏览器里打开预览；没反应就再点一次')}catch(err){toast('预览打不开：'+err.message)}}
document.addEventListener('click',function(e){
  var dl=e.target.closest('a[href^="http"]');if(dl&&isDevUrl(dl.href)){e.preventDefault();e.stopPropagation();openDev(dl.href);return}
  var si=e.target.closest('.img-stack img');if(si&&si.closest('.img-stack').dataset.dragged){e.preventDefault();e.stopPropagation();return}if(si){e.preventDefault();e.stopPropagation();openLightbox(Array.from(si.parentNode.querySelectorAll('img')).map(function(x){return x.getAttribute('src')}),+si.dataset.stackI||0);return}
  if(e.target.closest('#lightbox')){if(e.target.closest('.lb-close')||!e.target.closest('img'))closeLightbox();return}
  // 单张图（号发的 chat-img、用户发的 msg-img）：原地全屏看，不再跳网页
  var one=e.target.closest('img.chat-img,a.msg-img');if(one){e.preventDefault();e.stopPropagation();var im=one.tagName==='IMG'?one:one.querySelector('img');if(im)openLightbox([im.getAttribute('src')],0);return}
  var close=e.target.dataset.close;if(close)openVeil(close,false);
  var aid=e.target.dataset.account;if(aid){var a=state.accounts.find(function(x){return x.id===aid});if(a&&a.status==='connected'){$('accountSelect').value=aid;XWAccounts.select(aid);renderAccounts();updateChatMeta();savePref()}}
  var cpb=e.target.closest('[data-copy-code]');if(cpb){var pre=cpb.parentNode.querySelector('pre');copyText(pre?pre.textContent:'',cpb);return}
  var rb=e.target.closest('[data-root]');if(rb){decideRoot(rb.closest('.root-card'),rb.dataset.root,rb);return}
  var hb=e.target.closest('[data-handoff]');if(hb){decideHandoff(hb.closest('.handoff-card').dataset.msg,hb.dataset.handoff,hb);return}
  var delf=e.target.closest('[data-delete-file]');if(delf){e.stopPropagation();deleteFile(delf.dataset.deleteFile);return}
  var dela=e.target.closest('[data-delete-artifact]');if(dela){e.preventDefault();e.stopPropagation();deleteArtifact(dela.dataset.deleteArtifact);return}
  if(e.target.id==='filesManage'){state.manageFiles=!state.manageFiles;e.target.textContent=state.manageFiles?'完成':'整理';renderDrawerFiles();return}
  if(e.target.id==='artifactManage'){state.manageArtifacts=!state.manageArtifacts;e.target.textContent=state.manageArtifacts?'完成':'整理';showProjectStatus();return}
  var pvt=e.target.closest('[data-preview-path]');if(pvt&&!e.target.closest('[data-delete-artifact]')){e.preventDefault();e.stopPropagation();openPreview(pvt.dataset.previewPath);return}
  var ren=e.target.closest('[data-rename-session]');if(ren){e.stopPropagation();renameSession(ren.dataset.renameSession);return}
  var more=e.target.closest('[data-more]');if(more){var ut=more.previousElementSibling;var on=ut.classList.toggle('clamp');more.textContent=on?'展开全部':'收起';return}
  if(e.target.closest('.chat-head')&&!e.target.closest('button')&&state.session){if(_titleLong){_titleLong=false;return}window.scrollTo({top:0,behavior:'smooth'});return}
  var arc=e.target.closest('[data-archive-session]');if(arc){e.stopPropagation();archiveSession(arc.dataset.archiveSession,arc.dataset.archived==='1');return}
  if(e.target.id==='toggleArchived'){state.showArchived=!state.showArchived;renderSessions();return}
  if(e.target.id==='archiveProjectBtn'){archiveProject();return}
  if(e.target.id==='deployBar'){openDeploy();return}
  if(e.target.id==='deployGo'){startDeploy();return}
  if(e.target.id==='notesBtn'){openNotes();return}
  if(e.target.id==='notesSave'){saveNotes();return}
  if(e.target.id==='notesEdit'){var editing=!$('notesText').hidden;if(editing){$('notesText').value=(currentProject()||{}).notes||''}notesMode(!editing);return}
  var sid=e.target.closest('[data-session]');if(sid)openSession(sid.dataset.session);
  var rm=e.target.dataset.removePending;if(rm){var p=rm.split(':');state.pending[p[0]].splice(Number(p[1]),1);renderFileChips(p[0])}
  var rk=e.target.dataset.removeKnown;if(rk){var q=rk.split(':');state.selected[q[0]].delete(q.slice(1).join(':'));renderFileChips(q[0]);renderDrawerFiles()}
  var ef=e.target.closest('[data-existing-file]');if(ef){var target=state.session?'chat':'new',set=state.selected[target],id=ef.dataset.existingFile;set.has(id)?set.delete(id):set.add(id);renderDrawerFiles();renderFileChips(target)}
  var ft=e.target.closest('[data-file-target]');if(ft){state.fileTarget=ft.dataset.fileTarget==='drawer'?(state.session?'chat':'new'):ft.dataset.fileTarget;$('fileInput').click()}
});
$('backBtn').onclick=function(){if(state.session)closeSession();else history.length>1?history.back():location.href=HOME_URL};$('chatBack').onclick=closeSession;$('controlBtn').onclick=function(){renderAccounts();openVeil('controlVeil',true)};$('newProjectBtn').onclick=function(){openProjectForm(false)};$('projectEditBtn').onclick=function(){openProjectForm(true)};$('newProfileBtn').onclick=openProfiles;$('filesBtn').onclick=$('chatFiles').onclick=function(){renderDrawerFiles();openVeil('filesVeil',true)};$('gitBtn').onclick=showProjectStatus;$('codexBtn').onclick=openCodexDraft;$('projectForm').onsubmit=function(ev){return state.projectEdit?saveProject(ev):createProject(ev)};$('profileForm').onsubmit=createProfile;$('codexForm').onsubmit=saveCodexDraft;$('fileInput').onchange=function(){chooseFiles(this.files,state.fileTarget);this.value=''};$('reloadBtn').onclick=function(){if(state.busy&&!confirm('正在干活，刷新页面不会打断它（活在后台照做），回来能接着看。现在刷新？'))return;location.reload()};$('startBtn').onclick=startWindow;$('sendBtn').onclick=function(){if(state.busy)stopCurrent();else sendCurrent()};
$('projectSelect').onchange=function(){state.projectId=this.value;renderProject();savePref()};$('projectPicker').onclick=function(){if(state.projects.filter(function(x){return!x.archived}).length<2)openProjectForm(!!currentProject());else $('projectSelect').focus()};
$('accountSelect').onchange=function(){XWAccounts.select(this.value);renderAccounts();updateChatMeta();savePref()};['modelSelect','effortSelect','profileSelect'].forEach(function(id){$(id).onchange=function(){updateChatMeta();savePref()}});function fitInput(){var el=$('chatInput');el.style.height='auto';el.style.height=Math.min(el.scrollHeight,132)+'px'}
$('chatInput').addEventListener('input',function(){fitInput();var v=this.value;if(/^@[^\s@]*$/.test(v)){var q=v.slice(1).toLowerCase(),opts=state.members.map(function(m){return['@'+m.name,m.kind==='codex'?m.name+' · 在 '+hostName(m.host)+' 上干活':m.name+(m.home?' '+m.home:'')+' · 只这一句']}).filter(function(o){return !q||o[0].toLowerCase().indexOf(q)===1||o[1].toLowerCase().indexOf(q)>=0});
  var pop=$('mentionPop');if(!opts.length){hideMention();return}pop.innerHTML=opts.map(function(o){return'<button type="button" data-mention="'+o[0]+' "><b>'+o[0]+'</b><small>'+o[1]+'</small></button>'}).join('');pop.hidden=false}else hideMention()})
function hideMention(){var p=$('mentionPop');if(p)p.hidden=true}
document.addEventListener('click',function(e){var b=e.target.closest('[data-mention]');if(!b)return;var i=$('chatInput');i.value=b.dataset.mention;hideMention();i.focus();fitInput()});
$('chatInput').addEventListener('keydown',function(e){if((e.metaKey||e.ctrlKey)&&e.key==='Enter'){e.preventDefault();sendCurrent()}});
document.querySelectorAll('.veil').forEach(function(v){v.addEventListener('click',function(e){if(e.target===v)openVeil(v.id,false)})});
/* 背景图：中控设了 XW_WORKBENCH_WALLPAPER 就铺上（卡片会变成半透明，透出背景） */
function paintWallUrl(url){var bg=document.getElementById('wbBg');if(!bg){bg=document.createElement('div');bg.id='wbBg';document.body.prepend(bg);var veil=document.createElement('div');veil.id='wbVeil';document.body.prepend(veil)}
  bg.style.backgroundImage='url("'+String(url).replace(/"/g,'%22')+'")';document.body.classList.add('has-wall')}
setTimeout(checkDeploy,1500);
bootstrap().catch(function(){toast('工作台后端还没有上线');state.accounts=DEFAULT_MEMBERS.filter(function(m){return m.kind==='claude'}).map(function(m){return{id:m.id,name:m.name,home:m.home,status:'pending'}});state.profiles=FALLBACK_PROFILES;renderAccounts();renderProfiles();renderProject()});
})();
