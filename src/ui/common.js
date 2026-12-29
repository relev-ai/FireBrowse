"use strict";
const $=id=>document.getElementById(id);
function el(tag, attrs={}, ...children){
  const n=document.createElement(tag);
  for(const [k,v] of Object.entries(attrs)){
    if(k==="class")n.className=v;
    else if(k==="text")n.textContent=v;
    else if(k==="on")for(const [event,fn] of Object.entries(v))n.addEventListener(event,fn);
    else if(k==="disabled")n.disabled=Boolean(v);
    else if(v!==undefined&&v!==null)n.setAttribute(k,String(v));
  }
  for(const c of children.flat()) if(c!==null&&c!==undefined)n.append(c instanceof Node?c:document.createTextNode(String(c)));
  return n;
}
class ApiError extends Error{constructor(status,message){super(message);this.status=status;}}
async function apiRequest(token,path,{method="GET",body,blob=false,signal}={}){
  const headers={Authorization:"Bearer "+token};
  if(body!==undefined)headers["Content-Type"]="application/json";
  const r=await fetch(path,{method,headers,body:body===undefined?undefined:JSON.stringify(body),cache:"no-store",signal,redirect:"error"});
  if(!r.ok){
    let detail="HTTP "+r.status;
    try{const j=await r.json();if(typeof j.detail==="string")detail=j.detail;else if(Array.isArray(j.detail))detail=j.detail.map(e=>e.loc?.slice(1).join(".")+": "+e.msg).join("; ");}catch{}
    throw new ApiError(r.status,detail);
  }
  return blob?r.blob():r.json();
}
function text(id,value){$(id).textContent=String(value??"—");}
function show(id,on=true){$(id).hidden=!on;}
function badge(label,kind=""){return el("span",{class:"status "+kind,text:label});}
function number(v){return Number.isFinite(v)?new Intl.NumberFormat("en").format(v):"—";}
function fmtDate(seconds){return seconds?new Date(seconds*1000).toLocaleString():"—";}
function duration(seconds){if(!Number.isFinite(seconds))return "—";const m=Math.floor(seconds/60),h=Math.floor(m/60);return h? h+"h "+(m%60)+"m":m?m+"m":Math.max(0,Math.floor(seconds))+"s";}
function errorBox(id,error){const node=$(id);node.textContent=error?String(error.message||error):"";node.hidden=!error;}
let toastTimer;
function toast(message){text("toast",message);show("toast");clearTimeout(toastTimer);toastTimer=setTimeout(()=>show("toast",false),3600);}
function canonical(value){if(value===null||typeof value!=="object")return value;if(Array.isArray(value))return value.map(canonical);return Object.fromEntries(Object.keys(value).sort().map(k=>[k,canonical(value[k])]));}
function equal(a,b){return JSON.stringify(canonical(a))===JSON.stringify(canonical(b));}
function ports(value){const parts=value.split(",").map(x=>x.trim());if(!parts.length||parts.some(x=>!/^\d+$/.test(x)||Number(x)<1||Number(x)>65535)||parts.length>15)throw Error("Enter 1–15 comma-separated TCP ports (1–65535).");return [...new Set(parts.map(Number))];}
function replaceBlob(image,b){const old=image.dataset.blob;const url=URL.createObjectURL(b);image.dataset.blob=url;image.src=url;image.hidden=false;if(old)URL.revokeObjectURL(old);}
function clearBlob(image){if(image.dataset.blob)URL.revokeObjectURL(image.dataset.blob);delete image.dataset.blob;image.removeAttribute("src");image.hidden=true;}
