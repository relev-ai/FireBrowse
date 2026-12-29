"use strict";
let token="",settings=null,stats=null,users=[],offset=0,refreshing=false,connectionEpoch=0,editing=null,managed=null,previewUser=null;
const pageSize=100, sessionCards=new Map(), pendingPreviews=new Set();
const request=(path,options)=>apiRequest(token,"/v1/admin"+path,options);
const byId=id=>users.find(u=>u.id===id);
const running=id=>stats?.browsers?.find(b=>b.user_id===id);
const stateOf=u=>u.revoked_at?"revoked":running(u.id)?"running":"enabled";
const effective=u=>u?.config||settings?.defaults;
function connection(on){
  text("connection",on?"Connected":"Disconnected");$("connection").className="status "+(on?"running":"");
  for(const id of ["refresh","logout","new-user"])$(id).disabled=!on;
}
function clearSessions(){
  for(const card of sessionCards.values())clearBlob(card.img);
  sessionCards.clear();pendingPreviews.clear();$("sessions").replaceChildren(el("div",{class:"empty"},el("strong",{text:"No active sessions"}),"Connect to monitor your fleet."));
}
function signOut(){
  token="";settings=null;stats=null;users=[];offset=0;connectionEpoch++;editing=null;managed=null;previewUser=null;
  connection(false);clearSessions();clearBlob($("preview-image"));$("users").replaceChildren();
  for(const d of ["editor","manage","preview-dialog","token-dialog"])if($(d).open)$(d).close();
  text("issued-token","");text("updated","Not connected");
  for(const id of ["metric-active","metric-users","metric-memory","metric-requests"])text(id,"—");
  text("metric-capacity","Available capacity");text("metric-users-total","Total users");text("metric-cpu","vCPU allocation");text("metric-errors","Request errors");
  renderTable();errorBox("error",null);show("notice",false);$("login").showModal();
}
async function refresh(){
  if(!token||refreshing)return;
  refreshing=true;const epoch=connectionEpoch;
  try{
    const [s,u]=await Promise.all([request("/stats"),request("/users?limit="+pageSize+"&offset="+offset)]);
    if(epoch!==connectionEpoch)return;
    stats=s;users=u.users;
    renderMetrics();renderTable();renderSessions();
    text("updated","Updated "+new Date().toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit"}));
    errorBox("error",null);
    if($("manage").open&&managed){const current=byId(managed.id);if(current){managed=current;renderManage();}}
    refreshPreviews();
  }catch(e){if(epoch===connectionEpoch){if(e.status===401||e.status===403){signOut();errorBox("login-error",e);}else errorBox("error",e);}}
  finally{refreshing=false;}
}
async function refreshSettings(){settings=await request("/settings");}
function renderMetrics(){
  text("metric-active",number(stats.active));text("metric-capacity",number(stats.capacity)+" total slots");
  text("metric-users",number(stats.users_enabled));text("metric-users-total",number(stats.users_total)+" created users");
  text("metric-memory",(Number(stats.allocated_memory_mib||0)/1024).toFixed(1)+" GiB");
  text("metric-cpu",number(stats.allocated_vcpus||0)+" / "+number(stats.total_vcpus)+" vCPUs · "+number(stats.total_memory_mib)+" MiB budget");
  text("metric-requests",number(stats.requests));text("metric-errors",number(stats.errors)+" errors");
}
function policyLabel(u){
  const cfg=effective(u);
  if(!cfg)return "Host defaults";
  const n=cfg.network_policy;
  return (n.allow_internet?"Internet":"Restricted")+(n.allowed_destinations.length?" + "+n.allowed_destinations.length+" destination"+(n.allowed_destinations.length===1?"":"s"):"");
}
function renderTable(){
  const q=$("search").value.trim().toLowerCase(),selected=$("filter").value;
  const list=users.filter(u=>(!q||u.name.toLowerCase().includes(q)||u.id.toLowerCase().includes(q))&&
      (selected==="all"||selected==="enabled"&&!u.revoked_at||selected==="running"&&!!running(u.id)||selected==="revoked"&&!!u.revoked_at));
  $("users").replaceChildren();
  for(const u of list){
    const c=effective(u),state=stateOf(u);
    const name=el("td",{},el("span",{class:"user-name",text:u.name,title:u.name}),el("span",{class:"user-id",text:u.id.slice(0,8)+"…",title:u.id}));
    const status=el("td",{},badge(state==="running"?"Running":state==="revoked"?"Revoked":"Enabled",state));
    const policy=el("td",{},el("span",{text:policyLabel(u)}),el("span",{class:"user-id",text:u.config?"Custom":"Host defaults"}));
    const resources=el("td",{text:c?c.resources.vcpus+" vCPU · "+c.resources.memory_mib+" MiB":"—"});
    const requests=el("td",{text:number(u.requests)});
    const date=el("td",{class:"small muted",text:fmtDate(u.last_activity_at)});
    const manage=el("td",{},el("button",{class:"compact",text:"Manage",on:{click:()=>openManage(u)}}));
    $("users").append(el("tr",{},name,status,policy,resources,requests,date,manage));
  }
  if(!list.length)$("users").append(el("tr",{},el("td",{colspan:"7",class:"muted",text:token?"No matching users":"Connect to see users"})));
  text("table-count",list.length+" shown");
  text("page-info",stats?String(offset+1)+"–"+String(offset+users.length)+" of "+stats.users_total:"—");
  if(!users.length)text("page-info",stats?"0 of "+stats.users_total:"—");
  $("prev").disabled=!token||offset===0;$("next").disabled=!token||!stats||offset+users.length>=stats.users_total;
}
function renderSessions(){
  const alive=stats?.browsers||[], ids=new Set(alive.map(b=>b.user_id));
  text("live-count","("+alive.length+")");
  for(const [id,card] of sessionCards)if(!ids.has(id)){clearBlob(card.img);card.node.remove();sessionCards.delete(id);}
  if(!alive.length){$("sessions").replaceChildren(el("div",{class:"empty"},el("strong",{text:"No browsers running"}),"Start a browser from a user's management panel."));return;}
  if($("sessions").querySelector(".empty"))$("sessions").replaceChildren();
  for(const b of alive){
    const u=byId(b.user_id);
    let card=sessionCards.get(b.user_id);
    if(!card){
      const name=el("div",{class:"session-title truncate"}),meta=el("span",{}),img=el("img",{alt:"Session screenshot"}),placeholder=el("span",{class:"placeholder",text:"Waiting for preview"});img.hidden=true;
      const button=el("button",{class:"thumb",type:"button","aria-label":"Open full preview",on:{click:()=>openPreview(b.user_id)}},img,placeholder);
      const node=el("article",{class:"session"},el("div",{class:"session-head"},name,badge("Running","running")),button,
        el("div",{class:"session-foot"},meta,el("button",{class:"compact",text:"Manage",on:{click:async()=>{try{openManage(byId(b.user_id)||await request("/users/"+b.user_id));}catch(e){errorBox("error",e);}}}})));
      card={node,name,meta,img,placeholder,id:b.user_id,vmId:b.id};sessionCards.set(b.user_id,card);$("sessions").append(node);
    }
    if(card.vmId!==b.id){clearBlob(card.img);card.vmId=b.id;}
    card.name.textContent=u?.name||b.name||b.user_id.slice(0,8);
    card.name.title=u?.name||b.name||b.user_id;
    card.meta.textContent=b.vcpus+" vCPU · "+b.memory_mib+" MiB · "+duration(b.uptime_seconds);
    card.placeholder.textContent=$("preview-toggle").checked?"Waiting for preview":"Previews paused";
  }
}
async function refreshPreviews(){
  if(!token||!$("preview-toggle").checked)return;
  const epoch=connectionEpoch;
  for(const [id,card] of sessionCards){
    if(pendingPreviews.has(id))continue;
    pendingPreviews.add(id);const vmId=card.vmId;
    (async()=>{try{
      const image=await request("/users/"+id+"/preview",{blob:true});
      if(connectionEpoch!==epoch||sessionCards.get(id)!==card||card.vmId!==vmId||!$("preview-toggle").checked)return;
      if(image.type!=="image/png")throw Error("Invalid preview format");
      replaceBlob(card.img,image);
    }catch(e){
      if(connectionEpoch===epoch&&sessionCards.get(id)===card){
        if(!card.img.src)card.placeholder.textContent=e.status===409?"Browser busy":"Preview unavailable";
      }
    }finally{if(connectionEpoch===epoch)pendingPreviews.delete(id);}})();
  }
}
function addDestination(cidr="",p="80,443"){
  const input=el("input",{placeholder:"192.168.10.20/32","aria-label":"Destination CIDR",value:cidr,required:""});
  const port=el("input",{placeholder:"8080,443","aria-label":"Destination TCP ports",value:p,required:""});
  const row=el("div",{class:"dest-row"},input,port,el("button",{type:"button",class:"compact danger",text:"Remove",on:{click:()=>row.remove()}}));
  $("destinations").append(row);
}
function fillEditor(config){
  $("memory").value=config.resources.memory_mib;$("vcpus").value=config.resources.vcpus;$("max-tabs").value=config.resources.max_tabs;
  $("internet").checked=config.network_policy.allow_internet;$("dns").checked=config.network_policy.allow_dns;
  $("public-ports").value=config.network_policy.public_ports.join(",");
  $("idle").value=config.session_policy.idle_timeout_seconds;$("lifetime").value=config.session_policy.max_lifetime_seconds;
  const dl=config.download_policy;
  $("allow-downloads").checked=dl.enabled;$("dl-file").value=dl.max_file_mib;$("dl-quota").value=dl.quota_mib;$("dl-ttl").value=dl.retention_seconds;
  $("destinations").replaceChildren();for(const d of config.network_policy.allowed_destinations)addDestination(d.cidr,d.ports.join(","));
}
async function openEditor(user=null){
  try{
    await refreshSettings();
    editing=user;errorBox("editor-error",null);$("user-name").value=user?.name||"";
    $("memory").max=settings.limits.memory_mib;$("vcpus").max=settings.limits.vcpus;$("max-tabs").max=settings.limits.max_tabs;
    text("limits-hint","Host limits: "+settings.limits.memory_mib+" MiB / "+settings.limits.vcpus+" vCPUs per VM. Shared capacity also applies.");
    text("editor-title",user?"Edit user":"Create user");text("editor-subtitle",user?"Update this browser identity and its policy.":"Create an identity with its own browser and network policy.");text("save-user",user?"Save changes":"Create user");
    $("inherit").checked=user?user.config===null:true;fillEditor(user?.config||settings.defaults);
    $("policy-fields").disabled=$("inherit").checked;show("editor-warning",!!(user&&running(user.id)));
    if($("manage").open)$("manage").close();$("editor").showModal();
  }catch(e){errorBox("error",e);}
}
function readEditor(){
  if($("inherit").checked)return null;
  const dest=[...$("destinations").querySelectorAll(".dest-row")].map(row=>{
    const i=row.querySelectorAll("input");const cidr=i[0].value.trim();if(!cidr)throw Error("Destination CIDR is required.");return {cidr,ports:ports(i[1].value)};});
  const idle=Number($("idle").value),lifetime=Number($("lifetime").value);
  if(idle>lifetime)throw Error("Idle timeout cannot exceed maximum lifetime.");
  const file=Number($("dl-file").value),quota=Number($("dl-quota").value);
  if(file>quota)throw Error("Maximum file size cannot exceed download quota.");
  return {download_policy:{enabled:$("allow-downloads").checked,max_file_mib:file,quota_mib:quota,retention_seconds:Number($("dl-ttl").value)},
    resources:{memory_mib:Number($("memory").value),vcpus:Number($("vcpus").value),max_tabs:Number($("max-tabs").value)},
    network_policy:{allow_internet:$("internet").checked,allow_dns:$("dns").checked,public_ports:ports($("public-ports").value),allowed_destinations:dest},
    session_policy:{idle_timeout_seconds:idle,max_lifetime_seconds:lifetime}};
}
function showToken(value,description){text("issued-token",value);text("token-description",description+" Store this token securely; it is shown only once.");$("token-dialog").showModal();}
function openManage(user){managed=user;errorBox("manage-error",null);renderManage();if(!$("manage").open)$("manage").showModal();}
function makeAction(label,action,style=""){return el("button",{text:label,class:style,on:{click:()=>manageAction(action)}});}
function renderManage(){
  if(!managed)return;const u=managed,c=effective(u),vm=running(u.id);text("manage-name",u.name);text("manage-id",u.id);
  $("manage-meta").replaceChildren(el("div",{class:"row"},badge(stateOf(u),stateOf(u)),el("span",{class:"small muted",text:u.config?"Custom policy":"Host defaults"})),
    el("div",{class:"pill-line"},el("span",{class:"chip",text:number(u.requests)+" requests"}),el("span",{class:"chip",text:number(u.errors)+" errors"}),
      el("span",{class:"chip",text:(c?.resources.memory_mib||"—")+" MiB"}),el("span",{class:"chip",text:(c?.resources.vcpus||"—")+" vCPU"})),
    el("p",{class:"small muted",text:"Network: "+policyLabel(u)}),el("p",{class:"small muted",text:"Downloads: "+(c?.download_policy?.enabled?c.download_policy.max_file_mib+" MiB/file · "+c.download_policy.quota_mib+" MiB quota":"Disabled")}),el("p",{class:"small muted",text:"Created: "+fmtDate(u.created_at)}));
  $("manage-actions").replaceChildren();
  if(!u.revoked_at)$("manage-actions").append(makeAction("Edit configuration","edit","primary"));
  if(vm)$("manage-actions").append(makeAction("Stop browser","stop","danger"));
  else if(!u.revoked_at)$("manage-actions").append(makeAction("Start browser","start"));
  if(vm&&!u.revoked_at)$("manage-actions").append(makeAction("View screenshot","preview"));
  $("token-actions").replaceChildren();
  if(u.revoked_at)$("token-actions").append(makeAction("Restore + issue token","restore","primary"),makeAction("Delete permanently","purge","danger"));
  else $("token-actions").append(makeAction("Rotate token","rotate"),makeAction("Revoke user","revoke","danger"));
}
let managing=false;
async function manageAction(action){
  if(!managed||managing)return;const uid=managed.id;
  if(action==="edit"){await openEditor(managed);return}
  if(action==="preview"){$("manage").close();await openPreview(uid);return}
  const prompts={stop:"Stop this browser? Temporary cookies and tabs will be discarded.",rotate:"Rotate access token? The old token stops working.",revoke:"Revoke this user and stop its browser?",restore:"Restore this user and issue a new token?",purge:"Permanently delete the user, its configuration and its statistics? This cannot be undone."};
  if(prompts[action]&&!confirm(prompts[action]))return;
  managing=true;errorBox("manage-error",null);for(const b of $("manage").querySelectorAll("button"))b.disabled=true;
  const routes={start:["/browser","POST"],stop:["/browser","DELETE"],rotate:["/rotate-token","POST"],revoke:["","DELETE"],restore:["/restore","POST"],purge:["/purge","DELETE"]};
  try{
    const [suffix,method]=routes[action];
    const reply=await request("/users/"+uid+suffix,{method});
    $("manage").close();managed=null;
    if(reply.token)showToken(reply.token,action==="restore"?"User restored.":"Token rotated.");
    else toast(action==="revoke"&&!reply.browser_stopped?"User revoked; browser stop could not be confirmed. Retry stop.":"Operation complete");
    await refresh();
  }catch(e){errorBox("manage-error",e);}
  finally{managing=false;for(const b of $("manage").querySelectorAll("button"))b.disabled=false;}
}
async function openPreview(uid){previewUser=uid;clearBlob($("preview-image"));text("preview-title",byId(uid)?.name||"Session preview");show("preview-placeholder");text("preview-placeholder","Loading preview…");$("preview-dialog").showModal();await loadPreview();}
async function loadPreview(){const id=previewUser;if(!id)return;try{const blob=await request("/users/"+id+"/preview",{blob:true});if(id!==previewUser||!$("preview-dialog").open)return;if(blob.type!=="image/png")throw Error("Invalid preview format");replaceBlob($("preview-image"),blob);show("preview-placeholder",false);}catch(e){text("preview-placeholder",e.message);show("preview-placeholder");}}
$("login").addEventListener("cancel",e=>e.preventDefault());
$("login-form").addEventListener("submit",async e=>{
  e.preventDefault();$("login-button").disabled=true;errorBox("login-error",null);token=$("admin-token").value.trim();
  try{await refreshSettings();connectionEpoch++;connection(true);$("admin-token").value="";$("login").close();await refresh();}
  catch(err){token="";connection(false);errorBox("login-error",err);}
  finally{$("login-button").disabled=false;}
});
$("logout").onclick=signOut;$("refresh").onclick=refresh;$("new-user").onclick=()=>openEditor();
$("search").oninput=renderTable;$("filter").onchange=renderTable;
$("prev").onclick=()=>{if(refreshing)return;offset=Math.max(0,offset-pageSize);refresh();};$("next").onclick=()=>{if(refreshing)return;offset+=pageSize;refresh();};
$("preview-toggle").onchange=()=>{for(const card of sessionCards.values()){if(!$("preview-toggle").checked){clearBlob(card.img);card.placeholder.textContent="Previews paused";}}refreshPreviews();};
$("inherit").onchange=()=>{$("policy-fields").disabled=$("inherit").checked;};
$("add-dest").onclick=()=>{if($("destinations").children.length<64)addDestination();};
$("cancel-editor").onclick=$("editor-close").onclick=()=>$("editor").close();
$("editor-form").addEventListener("submit",async e=>{
  e.preventDefault();errorBox("editor-error",null);$("save-user").disabled=true;
  try{
    const config=readEditor(),name=$("user-name").value.trim();if(!name)throw Error("User name is required.");
    let reply;
    if(editing){
      const body={name};if(!equal(config,editing.config)){
        if(running(editing.id)&&!confirm("This policy change will stop the active browser. Continue?"))return;
        body.config=config;
      }
      reply=await request("/users/"+editing.id,{method:"PATCH",body});toast(reply.browser_stopped_for_policy_change?"Settings saved. Browser stopped.":"User updated");
    }else{
      reply=await request("/users",{method:"POST",body:{name,config}});
    }
    $("editor").close();if(reply.token)showToken(reply.token,"User created.");await refresh();
  }catch(err){errorBox("editor-error",err);}
  finally{$("save-user").disabled=false;}
});
$("manage-done").onclick=$("manage-close").onclick=()=>$("manage").close();
$("copy-token").onclick=async()=>{const value=$("issued-token").textContent;try{await navigator.clipboard.writeText(value);toast("Token copied");}catch{const sel=getSelection(),range=document.createRange();range.selectNodeContents($("issued-token"));sel.removeAllRanges();sel.addRange(range);toast("Token selected. Copy it manually.");}};
$("dismiss-token").onclick=()=>$("token-dialog").close();$("token-dialog").addEventListener("close",()=>text("issued-token",""));
$("preview-refresh").onclick=loadPreview;$("preview-close").onclick=$("preview-done").onclick=()=>$("preview-dialog").close();
$("preview-dialog").addEventListener("close",()=>{previewUser=null;clearBlob($("preview-image"));});
setInterval(refresh,6000);
connection(false);$("login").showModal();
