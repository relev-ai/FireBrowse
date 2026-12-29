"use strict";
let downloadBusy=false,downloadEpoch=0,downloadController=null,knownReady=new Set();
let token="",connected=false,paused=false,active=null,displayed=null,viewport={width:1280,height:800},epoch=0,refreshing=false,busy=false,queue=[],pointer=null,lastWheel=0;
const request=(path,options)=>apiRequest(token,"/v1/browser"+path,options);
const tabPath=(id=active)=>{if(!id)throw Error("Select a tab first.");return "/tabs/"+encodeURIComponent(id);};
function setStatus(label,kind=""){text("status",label);$("status").className="status "+kind;}
function controls(){
  for(const id of ["disconnect","stop","new","resize","pause","downloads-open"])$(id).disabled=!connected;
  for(const id of ["back","forward","reload","url","go","observe","typing","send","enter","tab-key","escape"])$(id).disabled=!connected||!active;
  $("download").disabled=!connected||!displayed;
  text("pause",paused?"Resume":"Pause");
}
function clearImage(message="Waiting for browser screenshot…"){clearBlob($("screen"));displayed=null;show("placeholder");$("placeholder").replaceChildren(el("strong",{text:message}));controls();}
function setActive(id,url){
  if(active!==id){active=id;epoch++;clearImage();}
  if(url!==undefined)$("url").value=url==="about:blank"?"":url;
  controls();
}
function reset(){
  downloadEpoch++;downloadController?.abort();downloadController=null;knownReady.clear();text("downloads-count","");if($("downloads-dialog").open)$("downloads-dialog").close();
  connected=false;token="";epoch++;active=null;paused=false;queue=[];text("session-id","No active browser");text("viewport-label","—");
  $("tabs").replaceChildren();$("url").value="";show("inspector",false);text("snapshot","");clearImage("Connect to your remote browser");setStatus("Disconnected");text("action-status","No browser connected");controls();
}
async function refresh(){
  if(!connected||paused||refreshing||busy)return;
  refreshing=true;const e=epoch;
  try{
    const d=await request("/tabs");if(e!==epoch)return;
    viewport=d.viewport||viewport;text("viewport-label",viewport.width+" × "+viewport.height+" px");
    if(!d.tabs.some(t=>t.id===active)){setActive(d.active_tab_id||d.tabs[0]?.id||null);if(e!==epoch)return;}
    $("tabs").replaceChildren();
    for(const t of d.tabs){
      const host=(()=>{try{return new URL(t.url).hostname||t.url;}catch{return t.url;}})();
      const select=el("button",{class:"tab-select",type:"button",on:{click:()=>{setActive(t.id,t.url);task(()=>request(tabPath(t.id)+"/activate",{method:"POST"}));}}},
        el("strong",{text:t.title||"New tab"}),el("small",{text:host||"about:blank"}));
      const close=el("button",{class:"tab-close",text:"✕","aria-label":"Close tab",on:{click:()=>task(async()=>{await request(tabPath(t.id),{method:"DELETE"});if(active===t.id)setActive(null);})}});
      $("tabs").append(el("div",{class:"tab-item "+(t.id===active?"selected":"")},select,close));
    }
    if(!active){clearImage("Open a new tab to start");return;}
    const current=d.tabs.find(t=>t.id===active);
    if(document.activeElement!==$("url")&&current)$("url").value=current.url==="about:blank"?"":current.url;
    const tid=active;const blob=await request(tabPath(tid)+"/screenshot",{blob:true});
    if(e!==epoch||tid!==active)return;
    if(blob.type!=="image/png")throw Error("Invalid screenshot format");
    replaceBlob($("screen"),blob);displayed=tid;show("placeholder",false);setStatus("Connected","running");controls();
  }catch(err){if(e===epoch){if(err.status===401){reset();errorBox("error",err);}else if(err.status===409){clearImage("Browser stopped");setStatus("Stopped");errorBox("error",err);}else{setStatus("Connection issue","busy");errorBox("error",err);}}}
  finally{refreshing=false;}
}
async function task(fn,{preserveFrame=true}={}){
  if(!connected)return;
  if(queue.length>=40){toast("Input queue is full");return;}
  queue.push({fn,sessionToken:token,preserveFrame});
  if(busy)return;
  busy=true;text("action-status","Sending input…");errorBox("error",null);
  try{
    while(queue.length&&connected){
      const item=queue.shift();if(item.sessionToken!==token)continue;epoch++;
      if(!item.preserveFrame)clearImage();
      try{await item.fn();}catch(e){errorBox("error",e);if(e.status===401){reset();break;}}
    }
  }finally{busy=false;text("action-status",connected?"Ready":"No browser connected");refresh();}
}
function openConnection(){errorBox("connect-error",null);$("connect-dialog").showModal();}
$("connect").onclick=openConnection;$("connect-cancel").onclick=$("connect-close").onclick=()=>$("connect-dialog").close();
$("connect-form").onsubmit=async e=>{
  e.preventDefault();$("connect-submit").disabled=true;errorBox("connect-error",null);
  try{
    reset();token=$("user-token").value.trim();setStatus("Starting…","busy");
    const vm=await request("",{method:"POST"});
    connected=true;epoch++;setStatus("Connected","running");text("session-id",vm.id||"Browser running");$("user-token").value="";$("connect-dialog").close();controls();await refresh();refreshDownloads();
  }catch(err){reset();errorBox("connect-error",err);}
  finally{$("connect-submit").disabled=false;}
};
$("disconnect").onclick=()=>{reset();toast("Disconnected. Browser stays running until its timeout.");};
$("stop").onclick=()=>{if(confirm("Destroy this microVM and discard its tabs and session data?"))task(async()=>{await request("",{method:"DELETE"});reset();toast("Browser destroyed");});};
$("new").onclick=()=>task(async()=>{const tab=await request("/tabs",{method:"POST",body:{}});setActive(tab.id,tab.url);});
function postAction(action,body){if(!displayed&&["click","drag","scroll"].includes(action))return;const tid=active;if(!tid)return;task(()=>request(tabPath(tid)+"/"+action,{method:"POST",body}));}
for(const id of ["back","forward","reload"])$(id).onclick=()=>postAction(id);
$("go").onclick=()=>{const url=$("url").value.trim();if(!/^https?:\/\//i.test(url)){errorBox("error",Error("Enter an HTTP or HTTPS URL."));return;}postAction("navigate",{url});};
$("url").addEventListener("keydown",e=>{if(e.key==="Enter")$("go").click();});
$("send").onclick=()=>{const value=$("typing").value;if(value){$("typing").value="";postAction("type",{text:value});}};
$("typing").addEventListener("keydown",e=>{if(e.key==="Enter")$("send").click();});
for(const [id,key] of [["enter","Enter"],["tab-key","Tab"],["escape","Escape"]])$(id).onclick=()=>postAction("key",{key});
$("pause").onclick=()=>{paused=!paused;controls();if(!paused)refresh();};
$("resize").onclick=()=>{$("width").value=viewport.width;$("height").value=viewport.height;$("resize-dialog").showModal();};
$("resize-cancel").onclick=()=>$("resize-dialog").close();
$("resize-form").onsubmit=e=>{e.preventDefault();const w=Number($("width").value),h=Number($("height").value);$("resize-dialog").close();task(async()=>{await request("/viewport",{method:"POST",body:{width:w,height:h}});clearImage();});};
$("observe").onclick=()=>{const tid=active;if(!tid)return;task(async()=>{const snap=await request(tabPath(tid)+"/snapshot");text("snapshot",snap.aria+(snap.truncated?"\n[Snapshot truncated]":""));show("inspector");});};
$("close-inspector").onclick=()=>show("inspector",false);
$("copy-snapshot").onclick=async()=>{try{await navigator.clipboard.writeText($("snapshot").textContent);toast("Snapshot copied");}catch{toast("Select and copy the snapshot manually.");}};
$("download").onclick=()=>{const url=$("screen").dataset.blob;if(!url)return;const a=el("a",{href:url,download:"firebrowse-screenshot.png"});document.body.append(a);a.click();a.remove();};
function position(e){
  const image=$("screen"),rect=image.getBoundingClientRect();
  if(!image.naturalWidth||!rect.width)return null;
  return {x:Math.min(image.naturalWidth-1,Math.max(0,Math.floor((e.clientX-rect.left)*image.naturalWidth/rect.width))),
          y:Math.min(image.naturalHeight-1,Math.max(0,Math.floor((e.clientY-rect.top)*image.naturalHeight/rect.height)))};
}
$("screen").addEventListener("pointerdown",e=>{if(!connected||displayed!==active)return;e.preventDefault();$("screen").focus();pointer={p:position(e),tab:active,button:e.button};$("screen").setPointerCapture(e.pointerId);});
$("screen").addEventListener("pointerup",e=>{if(!pointer)return;const previous=pointer;pointer=null;const end=position(e);if(!end||!previous.p||previous.tab!==active||displayed!==active)return;const delta=Math.abs(end.x-previous.p.x)+Math.abs(end.y-previous.p.y);if(delta>10&&previous.button===0)postAction("drag",{start:previous.p,end});else postAction("click",{...end,button:previous.button===2?"right":previous.button===1?"middle":"left",count:1});});
$("screen").addEventListener("pointercancel",()=>pointer=null);$("screen").addEventListener("contextmenu",e=>e.preventDefault());
$("screen").addEventListener("wheel",e=>{if(!connected||displayed!==active)return;e.preventDefault();if(Date.now()-lastWheel<280)return;lastWheel=Date.now();postAction("scroll",{dx:Math.round(Math.max(-1200,Math.min(1200,e.deltaX))),dy:Math.round(Math.max(-1200,Math.min(1200,e.deltaY)))});},{passive:false});
$("screen").addEventListener("keydown",e=>{
  if(!connected||displayed!==active)return;
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="v")return; // handled by paste below
  if(["Shift","Control","Alt","Meta"].includes(e.key))return;
  if(e.key.length===1&&!e.ctrlKey&&!e.metaKey&&!e.altKey){e.preventDefault();postAction("type",{text:e.key});return;}
  if(["Enter","Tab","Escape","Backspace","Delete","ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Home","End","PageUp","PageDown"].includes(e.key)||((e.ctrlKey||e.metaKey||e.altKey)&&e.key.length===1)){
    e.preventDefault();const mods=[];if(e.ctrlKey||e.metaKey)mods.push("Control");if(e.altKey)mods.push("Alt");if(e.shiftKey)mods.push("Shift");postAction("key",{key:[...mods,e.key].join("+")});
  }
});
$("screen").addEventListener("paste",e=>{if(!connected||displayed!==active)return;e.preventDefault();const value=e.clipboardData?.getData("text/plain");if(value)postAction("type",{text:value});});
const sizeLabel=n=>Number.isFinite(n)?(n>=1048576?(n/1048576).toFixed(1)+" MiB":n>=1024?(n/1024).toFixed(1)+" KiB":n+" B"):"—";
function renderDownloads(data){
  const enabled=data.policy.enabled;
  text("downloads-usage",enabled?sizeLabel(data.used_bytes)+" of "+sizeLabel(data.quota_bytes):"Downloads disabled");
  text("downloads-policy",enabled?sizeLabel(data.policy.max_file_mib*1048576)+" max per file":"Set by administrator");
  $("downloads-progress").max=data.quota_bytes||1;$("downloads-progress").value=Math.min(data.used_bytes,data.quota_bytes||1);
  const ready=data.downloads.filter(d=>d.status==="ready");
  text("downloads-count",ready.length?"("+ready.length+")":"");
  const fresh=ready.filter(d=>!knownReady.has(d.id));knownReady=new Set(ready.map(d=>d.id));
  if(fresh.length&&!$("downloads-dialog").open)toast(fresh.length===1?"Download ready: "+fresh[0].filename:fresh.length+" downloads ready");
  if(!$("downloads-dialog").open)return;
  $("downloads-list").replaceChildren();
  if(!data.downloads.length)$("downloads-list").append(el("p",{class:"muted small",text:enabled?"No downloads yet. Download a file from a website to see it here.":"Your administrator has disabled downloads."}));
  for(const d of data.downloads){
    const status=d.status==="ready"?"Ready":d.status==="pending"?"Downloading":"Failed";
    const detail=d.status==="ready"?sizeLabel(d.size_bytes)+" · Expires "+fmtDate(d.expires_at):
      d.status==="pending"?"Waiting for completion":d.error||"Download failed";
    const save=el("button",{class:"compact primary",text:"Save",disabled:d.status!=="ready"||downloadBusy,on:{click:()=>saveDownload(d)}});
    const remove=el("button",{class:"compact",text:d.status==="pending"?"Cancel":"Delete",on:{click:async()=>{
      if(!confirm((d.status==="pending"?"Cancel ":"Delete ")+d.filename+"?"))return;
      try{await request("/downloads/"+encodeURIComponent(d.id),{method:"DELETE"});await refreshDownloads();}
      catch(e){errorBox("downloads-error",e);}
    }}});
    $("downloads-list").append(el("article",{class:"download-row"},
      el("div",{class:"download-details"},el("strong",{text:d.filename,title:d.filename}),el("small",{text:detail})),
      badge(status,d.status==="ready"?"running":d.status==="pending"?"busy":"revoked"),el("div",{class:"row"},save,remove)));
  }
}
let downloadsRefreshing=false;
async function refreshDownloads(){
  if(!connected||downloadsRefreshing)return;
  // Do not keep a paused viewer's browser alive merely to look for files.
  if(paused&&!$("downloads-dialog").open)return;
  downloadsRefreshing=true;const e=downloadEpoch;
  try{
    const data=await request("/downloads");
    if(e!==downloadEpoch||!connected)return;
    renderDownloads(data);errorBox("downloads-error",null);
  }catch(err){if(e===downloadEpoch&&$("downloads-dialog").open)errorBox("downloads-error",err);}
  finally{downloadsRefreshing=false;}
}
async function saveDownload(d){
  if(downloadBusy||!connected)return;
  downloadBusy=true;const e=downloadEpoch;downloadController=new AbortController();
  try{
    const blob=await request("/downloads/"+encodeURIComponent(d.id)+"/file",{blob:true,signal:downloadController.signal});
    if(e!==downloadEpoch||!connected)return;
    if(blob.type!=="application/octet-stream"||blob.size!==d.size_bytes)throw Error("Incomplete or unexpected download");
    const url=URL.createObjectURL(blob),a=el("a",{href:url,download:d.filename});
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);toast("Download saved");
  }catch(err){if(e===downloadEpoch)errorBox("downloads-error",err);}
  finally{downloadBusy=false;downloadController=null;if(e===downloadEpoch)refreshDownloads();}
}
$("downloads-open").onclick=()=>{$("downloads-dialog").showModal();refreshDownloads();};
$("downloads-close").onclick=$("downloads-done").onclick=()=>$("downloads-dialog").close();
$("downloads-refresh").onclick=refreshDownloads;
setInterval(refreshDownloads,3500);
setInterval(refresh,1500);reset();openConnection();
