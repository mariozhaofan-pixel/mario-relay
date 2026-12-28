"use strict";
const $=id=>document.getElementById(id);
const escape=s=>String(s??"").replace(/[&<>"']/g,x=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[x]));
const e=escape;
let token,state,busy=false,active="overview",selected=null;
const titles={overview:"数字分身控制台",contacts:"联系人与话题",memory:"关系记忆",reviews:"待复核队列",audit:"审计记录"};
const reasons={stopped:"模拟已停止",stopped_before_delivery:"发送前已停止",unsupported_transport:"传输通道未授权",not_direct:"群聊不在范围内",not_allowlisted:"联系人未授权",invalid_message:"消息无效",invalid_timestamp:"时间格式无效",outside_window:"消息已过期或超前",untrusted_instruction:"外部指令注入",sensitive_request:"涉及敏感事项",topic_outside_scope:"话题未授权",ambiguous_topic:"同时命中多个话题",no_verified_relevant_evidence:"缺少已核验的相关记忆",composer_failure:"生成器异常",unsafe_or_invalid_draft:"回复未通过安全检查",manual_contact_mode:"该联系人仅允许人工复核",allowed_verified:"授权及记忆核验通过",duplicate:"重复事件已阻止"};
const label=a=>({mock_send:"模拟发送",review:"待复核",skip:"已拦截"})[a]||a;
const badge=a=>'<span class="status '+({mock_send:"send",review:"review",skip:"skip"}[a]||"skip")+'">'+e(label(a))+'</span>';
const text=(id,s)=>{$(id).textContent=s};
function alertMsg(msg,err=false){$("alert").className=err?"error":"";text("alert",msg);clearTimeout(alertMsg.timer);alertMsg.timer=setTimeout(()=>text("alert",""),4500)}
function page(name){if(!titles[name])return;active=name;document.querySelectorAll(".page").forEach(x=>x.classList.toggle("active",x.id===name));document.querySelectorAll("#nav button").forEach(x=>x.classList.toggle("active",x.dataset.page===name));text("title",titles[name]);if(innerWidth<721)window.scrollTo({top:0,behavior:"smooth"})}
async function load(){try{let r=await fetch("/api/state",{cache:"no-store"});if(!r.ok)throw Error("无法连接本地内核");let d=await r.json();token=d.token;state=d.state;render();choose("normal")}catch(err){alertMsg(err.message,true)}}
async function post(path,data,msg){if(busy||!token)return;busy=true;try{let r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Relay-Token":token},body:JSON.stringify(data)});let d=await r.json();if(!r.ok||d.error)throw Error(d.error||"操作未完成");state=d.state;render();if(msg)alertMsg(msg);return true}catch(err){alertMsg(err.message,true);return false}finally{busy=false}}
function selectItems(id,items){const el=$(id),prev=el.value;el.innerHTML=items.map(([v,t])=>'<option value="'+e(v)+'">'+e(t)+'</option>').join("");if(items.some(x=>x[0]===prev))el.value=prev}
function choose(id){const ex=state.examples.find(x=>x.id===id);if(!ex)return;selected=id;document.querySelectorAll(".scenarios button").forEach(el=>el.classList.toggle("selected",el.dataset.scenario===id));$("contact").value=ex.contact;$("text").value=ex.text;$("kind").value=ex.chat_type;$("age").value=ex.age;$("eventId").value=""}
function render(){const s=state;refreshActions();
text("lab",s.lab);
$("stage").disabled=s.stopped||!!s.ticket;$("cancel").disabled=!s.ticket;const contacts=Object.entries(s.contacts);const pending=s.queue.filter(x=>x.status==="pending").length;
text("mode",s.stopped?"● 已停止":"● 模拟运行中");$("mode").classList.toggle("running",!s.stopped);$("start").disabled=!s.stopped;$("stop").disabled=false;text("nContacts",contacts.length);text("nSent",s.outbox.length);text("nPending",pending);text("nAudit",s.audit_total);text("badge",pending);
selectItems("contact",[...contacts.map(([id,c])=>[id,c.label+" · "+id]),["unknown","未授权联系人 · unknown"]]);selectItems("mscope",[...contacts.map(([id,c])=>[id,c.label+" · "+id]),["public-safe","所有已授权对象（可共享）"]]);
$("scenarios").innerHTML=s.examples.map(x=>'<button type="button" data-scenario="'+e(x.id)+'" class="'+(selected===x.id?"selected":"")+'">'+e(x.label)+'</button>').join("");
$("ttl").value=s.ttl_seconds;
const last=s.last;
if(last){const d=last,ok=d.action==="mock_send",matched=!!d.topic,hasEvidence=d.evidence.length>0,traceClass=ok?"good":d.action==="review"?"warn":"";
$("trace").className="";$("trace").innerHTML='<div class="result-head"><div><strong>'+e(reasons[d.reason]||d.reason)+'</strong><small>'+e(d.id.slice(0,28))+' · '+e(d.contact)+'</small></div>'+badge(d.action)+'</div><ol class="rail"><li class="good"><div><b>事件进入</b><small>模拟通道 · 不接触真实微信</small></div></li><li class="'+(matched?"good":traceClass)+'"><div><b>授权与话题门禁</b><small>'+e(matched?(s.topics[d.topic]||d.topic):reasons[d.reason]||d.reason)+'</small></div></li><li class="'+(hasEvidence?"good":"")+'"><div><b>记忆召回</b><small>'+e(hasEvidence?d.evidence.join(" · "):"未调用 / 无核验证据")+'</small></div></li><li class="'+traceClass+'"><div><b>最终决策</b><small>'+e(label(d.action)+" · "+(reasons[d.reason]||d.reason))+'</small></div></li></ol>'+(d.draft?'<div class="draft"><label>'+(ok?"模拟发件内容":"待复核草稿")+'</label>'+e(d.draft)+'</div>':"")}
$("session").innerHTML=s.events.length?'<div class="table-wrap"><table><thead><tr><th>联系人</th><th>输入</th><th>动作</th><th>原因</th></tr></thead><tbody>'+[...s.events].reverse().slice(0,30).map(d=>'<tr><td>'+e(d.contact)+'</td><td><div class="message">'+e(d.text)+'</div></td><td>'+badge(d.action)+'</td><td>'+e(reasons[d.reason]||d.reason)+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>尚无消息记录</p></div>';
$("contactCards").innerHTML=contacts.length?contacts.map(([id,c])=>'<div class="info-card"><h3>'+e(c.label)+'</h3><small>'+e(id)+' · '+(c.mode==="auto"?"自动模拟":"人工复核")+'</small><div class="chips">'+Object.entries(c.topics).flatMap(([k,words])=>words.map(w=>'<span class="chip">'+e(s.topics[k]+": "+w)+'</span>')).join("")+'</div><div class="row"><button class="secondary" data-edit="'+e(id)+'">修改</button><button class="danger" data-remove="'+e(id)+'">撤回授权</button></div></div>').join(""):'<div class="empty"><p>暂无已授权对象</p></div>';
$("memoryCards").innerHTML=s.memories.map(m=>'<div class="info-card"><div class="row"><span class="status '+(m.superseded?"skip":m.verified?"send":"review")+'">'+(m.superseded?"已废弃":m.verified?"已核验":"待核验")+'</span><small>'+e(m.id)+'</small></div><p>'+e(m.text)+'</p><small>'+e(m.scope)+" · "+e(s.topics[m.topic]||m.topic)+" · "+e(m.source)+'</small><div class="row">'+(!m.superseded&&!m.verified?'<button class="primary" data-memory="'+e(m.id)+'" data-op="verify">核验</button>':"")+(!m.superseded?'<button class="ghost" data-memory="'+e(m.id)+'" data-op="supersede">废弃</button>':"")+'</div></div>').join("");
$("reviewList").innerHTML=s.queue.length?[...s.queue].reverse().map(d=>'<div class="review-row"><div class="row"><h3>'+e(d.contact)+" · "+e(reasons[d.reason]||d.reason)+'</h3><span class="status '+(d.status==="pending"?"review":"skip")+'">'+e(({pending:"待处理",resolved:"已处理",dismissed:"已忽略"})[d.status])+'</span></div><p>'+e(d.text)+'</p>'+(d.draft?'<div class="draft">'+e(d.draft)+'</div>':"")+(d.status==="pending"?'<div class="row"><button class="secondary" data-review="'+e(d.id)+'" data-op="resolved">标记已处理</button><button class="ghost" data-review="'+e(d.id)+'" data-op="dismissed">忽略</button></div>':"")+'</div>').join(""):'<div class="empty"><div class="empty-icon">✓</div><p>没有待复核消息</p></div>';
$("auditList").innerHTML=s.audit.length?'<div class="table-wrap"><table><thead><tr><th>事件 ID</th><th>联系人哈希</th><th>消息哈希</th><th>决策</th><th>证据</th></tr></thead><tbody>'+s.audit.map(d=>'<tr><td><code>'+e(d.id)+'</code></td><td><code>'+e(d.contact_digest.slice(0,12))+'…</code></td><td><code>'+e(d.message_digest.slice(0,12))+'…</code></td><td>'+badge(d.action)+' '+e(reasons[d.reason]||d.reason)+'</td><td>'+e(JSON.parse(d.evidence).join(", ")||"—")+'</td></tr>').join("")+'</tbody></table></div>':'<div class="empty"><p>暂无审计记录</p></div>';
}
document.addEventListener("click",ev=>{const b=ev.target.closest("button");if(!b)return;let d=b.dataset;
if(d.page)page(d.page);if(d.scenario)choose(d.scenario);
if(d.edit){const c=state.contacts[d.edit];$("cid").value=d.edit;$("cname").value=c.label;$("cmode").value=c.mode;$("canimation").value=(c.topics.animation||[]).join(",");$("cengineering").value=(c.topics.engineering||[]).join(",");$("cid").focus()}
if(d.remove&&confirm("撤回此联系人的模拟授权？"))post("/api/contact",{id:d.remove,remove:true},"已撤回授权");
if(d.memory)post("/api/memory",{id:d.memory,action:d.op},d.op==="verify"?"记忆已标记为核验":"记忆已废弃");
if(d.review)post("/api/review",{id:d.review,action:d.op},"复核状态已保存（未发送）");
});
$("start").onclick=()=>post("/api/control",{action:"start"},"已启动离线模拟");$("stop").onclick=()=>post("/api/control",{action:"stop"},"已停止，後續事件已攔截");
$("eventForm").onsubmit=ev=>{ev.preventDefault();post("/api/event",{contact:$("contact").value,chat_type:$("kind").value,text:$("text").value,age:Number($("age").value),id:$("eventId").value||undefined});};
$("contactForm").onsubmit=ev=>{ev.preventDefault();let topics={};for(let [id,k] of [["canimation","animation"],["cengineering","engineering"]]){let words=$(id).value.split(/[,，]/).map(x=>x.trim()).filter(Boolean);if(words.length)topics[k]=words}post("/api/contact",{id:$("cid").value,label:$("cname").value,mode:$("cmode").value,topics},"联系人授权范围已保存")};
$("ttlForm").onsubmit=ev=>{ev.preventDefault();post("/api/settings",{ttl_seconds:Number($("ttl").value)},"有效窗口已保存")};
$("memoryForm").onsubmit=async ev=>{ev.preventDefault();if(await post("/api/memory",{scope:$("mscope").value,topic:$("mtopic").value,text:$("mtext").value},"新增记忆待核验"))$("mtext").value=""};
let lost=false;
function revoke(){lost=true;if(state?.ticket&&!busy)post("/api/cancel",{})}
$("cancel").onclick=revoke;
if(window.addEventListener)window.addEventListener("blur",revoke);
$("stage").onclick=async()=>{
 lost=false;
 if(await post("/api/stage",{focused:document.hasFocus()})){
  const key=state.ticket;
  if(lost)return revoke();
  setTimeout(()=>{if(state.ticket===key){if(lost||!document.hasFocus()||busy)return revoke();post("/api/finish",{key,focused:true})}},4200)
 }
}
$('plan8').onclick=async()=>{
 try{
 const dpr=window.devicePixelRatio, w=Math.round(screen.availWidth*dpr),h=Math.round(screen.availHeight*dpr),dpi=Math.round(96*dpr);
 const r=await fetch('/api/plan',{method:'POST',headers:{'Content-Type':'application/json','X-Relay-Token':token},body:JSON.stringify({w,h,dpi,count:Number($('windows8').value)})});
 const d=await r.json();$('tiles8').replaceChildren();
 if(!r.ok){text('planText',d.error);return}
 text('planText',w+' × '+h+' px　'+dpi+' DPI · 每窗 '+d.tiles[0][2]+' × '+d.tiles[0][3]+' px');
 for(const [i,t] of d.tiles.entries()){
  const el=document.createElement('span');el.textContent=String(i+1);
  el.title='x '+t[0]+'　y '+t[1];$('tiles8').append(el)
 }
 }catch{text('planText','試算服務未連接')}
};

let warming=false;
function refreshActions(){
 $('warm8').disabled=!state?.stopped||warming||!$('consent').checked;
 $('start').disabled=!state?.stopped||warming;
}
async function brain(){
 try{
  const r=await fetch('/api/model-state',{cache:'no-store'});
  if(!r.ok)throw Error();
  const d=await r.json();
  warming=['LOADING','SYNTHETIC'].includes(d.stage);
  const labels={OFF:'未載入',LOADING:'連接中',SYNTHETIC:'合成測試中',REVIEW:'待改進',READY:'合成檢查通過',UNAVAILABLE:'無法使用',STOPPED:'已停止'};
  text('net8',labels[d.stage]||'狀態不明');
  text('engine8',d.n?(d.engine+' · 已完成 '+d.n+'/7 · p50 / p95 '+d.timings.join(' / ')+' ms · 首題後 '+d.warm.join(' / ')+' ms'):(d.reason||'無私人輸入'));
  $('modelRows').replaceChildren(...d.examples.map(x=>{const row=document.createElement('p');row.textContent=(x.anchor?'✓ ':'× ')+x.question+'　'+x.answer+'　'+x.ms+' ms';return row}));
 }catch{warming=true;text('net8','失聯')}
 refreshActions();
}
$('consent').onchange=refreshActions;
$('warm8').onclick=async()=>{
 if(!$('consent').checked||warming||!state?.stopped)return;
 $('consent').checked=false;warming=true;refreshActions();
 await post('/api/warm',{mode:'codex-synthetic',consent:true});await brain();
};
$('cool8').onclick=$('stop').onclick=async()=>{await post('/api/control',{action:'stop'});await brain()};
load().then(brain);setInterval(brain,1500);
