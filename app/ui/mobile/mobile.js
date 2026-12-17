"use strict";
const $ = id => document.getElementById(id);
const make = (tag, text) => {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
};
let data, chosen, savedY = 0, mode = "start", timer, generation = 0, detailNo = 0;
const url = (path, params) => "/" + path + "?" + new URLSearchParams(params);
const message = text => { $("message").textContent = text; };
function options(el, items, preferred) {
  el.replaceChildren(...items.map(([name, value]) => new Option(name, value)));
  if (items.some(([,value]) => String(value) === String(preferred))) el.value = preferred;
}
function leaveDetail() {
  ++detailNo;
  $("detail").hidden = true;
  $("content").replaceChildren();
}
function login(text) {
  ++generation;
  leaveDetail();
  $("login").hidden = false;
  $("home").hidden = $("refresh").hidden = true;
  $("cards").replaceChildren();
  $("radar").removeAttribute("src");
  data = null;
  message(text);
}
async function api(path, init) {
  const res = await fetch(path, init);
  if (res.status === 401) {
    login("请扫码或输入配对码。已配对的设备请在电脑上重新开启连接。");
    throw new Error("auth");
  }
  if (!res.ok) throw new Error("request");
  return res.status === 204 ? null : res.json();
}
async function connect(code) {
  $("code").value = "";
  try {
    await api("/pair", {method:"POST",headers:{"X-Nade-Pair":"1"},body:code});
    await catalog();
  } catch {
    login("配对未成功，请确认配对码仍有效，或在电脑端重新开启。");
  }
}
$("login").onsubmit = event => {event.preventDefault(); connect($("code").value.trim());};
async function catalog() {
  try {
    const info = await api("/catalog");
    message("");
    leaveDetail();
    $("login").hidden = true;
    $("refresh").hidden = false;
    $("home").hidden = !info.maps.length;
    if (!info.maps.length) return message("还没有可查询的卡片。在电脑端保存后点击刷新。");
    options($("maps"),info.maps.map(m=>[m.name,m.id]),$("maps").value || info.selected);
    await load();
  } catch(e) {
    if (e.message !== "auth") message("无法连接电脑，请检查局域网和电脑端服务。");
  }
}
async function load() {
  const seq = ++generation;
  ++detailNo;
  const id = $("maps").value;
  if (!id) return;
  try {
    const result = await api(url("list",{id,q:$("query").value}));
    if (seq !== generation) return;
    data = result;
    message("");
    chosen = null;
    options($("kind"),[["全部类型",""], ...Array.from(new Set(data.cards.map(c=>c.kind)),k=>[k,k])],$("kind").value);
    options($("pack"),[["全部道具包",""], ...data.packs.map(p=>[p.name,p.id])],$("pack").value);
    const labels = {default:"主层",lower:"下层",higher1:"上层"};
    options($("floor"),data.floors.map(f=>[labels[f]||f,f]),$("floor").value);
    $("floor").parentElement.hidden = data.floors.length < 2;
    changeFloor();
  } catch(e) {
    if (seq !== generation || e.message === "auth") return;
    $("home").hidden = true;
    message("查询失败，请检查电脑端连接后刷新。");
  }
}
function changeFloor() {
  if (!data) return;
  const image = $("radar");
  image.hidden = !data.floors.length;
  if (data.floors.length) {
    const src = url("radar",{id:$("maps").value,floor:$("floor").value});
    if (image.getAttribute("src") !== src) image.src = src;
  } else image.removeAttribute("src");
  chosen = null;
  render();
}
$("radar").onerror = () => {
  $("radar").hidden = true;
  $("pins").replaceChildren();
  $("tip").textContent = "底图加载失败，可继续使用列表查询";
};
function render() {
  if (!data) return;
  const pack = data.packs.find(p=>p.id===$("pack").value);
  const side = $("side").value, kind = $("kind").value;
  let cards = data.cards.filter(c=>(!side || c.side===side || c.side==="both") &&
    (!kind || c.kind===kind) && ($("favorite").getAttribute("aria-pressed")!=="true" || c.favorite) &&
    (!pack || pack.ids.includes(c.id)));
  const ids = new Set(cards.map(c=>c.id));
  $("area").hidden = mode==="plain";
  $("pins").replaceChildren();
  const groups = new Map();
  let stale = false;
  for (const m of data.points) {
    if (!ids.has(m.lineup_id) || m.role!==mode || m.section!==$("floor").value) continue;
    const key = m.x+","+m.y;
    if (!groups.has(key)) groups.set(key, {x:m.x,y:m.y,ids:[]});
    groups.get(key).ids.push(m.lineup_id);
    stale ||= m.stale;
  }
  if (!groups.has(chosen)) chosen = null;
  for (const [key,g] of groups) {
    const pin = make("button","");
    pin.className = "pin "+mode+(chosen===key?" chosen":"");
    pin.style.left = g.x*100+"%";
    pin.style.top = g.y*100+"%";
    pin.append(make("span",g.ids.length>1?g.ids.length:""));
    pin.setAttribute("aria-label","查看此处的 "+g.ids.length+" 张卡片");
    pin.onclick = () => {chosen=chosen===key?null:key;render();};
    $("pins").append(pin);
  }
  $("tip").textContent = !data.floors.length?"电脑端尚无底图，仍可查列表":
    (groups.size?"点击标记筛选，再点取消":"本层暂无对应标记")+" · 二维图像标记，非世界坐标"+(stale?" · 底图已更新，请复核":"");
  if (chosen) cards = cards.filter(c=>groups.get(chosen).ids.includes(c.id));
  $("count").textContent = (chosen?"已选点位 · ":"")+"共 "+cards.length+" 张卡片";
  $("cards").replaceChildren();
  if (!cards.length) {
    const empty = make("p","没有匹配的卡片，试试重置筛选");
    empty.id="empty";
    $("cards").append(empty);
  }
  for (const c of cards) {
    const btn = make("button",""), body = make("div","");
    btn.className = "card";
    const route = [c.start,c.target].filter(Boolean).join(" → ");
    body.append(make("strong",(c.favorite?"★ ":"")+c.name),
      make("small",[c.side==="both"?"通用":c.side.toUpperCase(),c.kind,route].filter(Boolean).join(" · ")));
    btn.append(body,make("i","›"));
    btn.onclick = ()=>showDetail(c.id);
    $("cards").append(btn);
  }
}
async function showDetail(id) {
  const seq = ++detailNo;
  clearTimeout(timer);
  try {
    const d = await api(url("detail",{id}));
    if (seq!==detailNo) return;
    message("");
    savedY = scrollY;
    $("home").hidden=true;
    $("detail").hidden=false;
    const root=$("content");
    root.replaceChildren(make("h1",d.name),make("small",d.meta),make("p",d.instructions));
    const labels={stand:"站位图",aim:"瞄准图",throw:"出手图",result:"落点图",clip:"教学短片"};
    for (const role of ["stand","aim","clip","throw","result"]) {
      if (!d.media.includes(role)) continue;
      const media=document.createElement(role==="clip"?"video":"img");
      if (role==="clip") {media.controls=true;media.playsInline=true;media.preload="metadata";}
      else media.alt=labels[role];
      media.onerror=()=>media.replaceWith(make("p","素材暂时不可用"));
      media.src=url("media",{id,role});
      root.append(make("h3",labels[role]),media);
    }
    history.pushState({detail:true},"",location.pathname);
    window.scrollTo(0,0);
  } catch(e) {if(e.message!=="auth")message("此卡片暂时不可用，请刷新。");}
}
window.onpopstate=()=>{
  if ($("detail").hidden) return;
  leaveDetail();$("home").hidden=false;window.scrollTo(0,savedY);
};
$("back").onclick=()=>history.back();
$("refresh").onclick=catalog;
$("maps").onchange=()=>{$("pack").value="";$("kind").value="";$("query").value="";load();};
$("floor").onchange=changeFloor;
$("query").oninput=()=>{clearTimeout(timer);timer=setTimeout(load,160);};
for(const id of ["kind","pack","side"]) $(id).onchange=()=>{chosen=null;render();};
for(const id of ["start","target","plain"]) $(id).onclick=()=>{
  mode=id;chosen=null;
  for(const key of ["start","target","plain"]) $(key).setAttribute("aria-pressed",String(key===mode));
  render();
};
$("favorite").onclick=()=>{
  const active=$("favorite").getAttribute("aria-pressed")!=="true";
  $("favorite").setAttribute("aria-pressed",String(active));
  $("favorite").textContent=active?"★ 收藏":"☆ 收藏";
  chosen=null;render();
};
$("clear").onclick=()=>{
  for (const id of ["kind","side","pack","query"]) $(id).value="";
  $("favorite").setAttribute("aria-pressed","false");$("favorite").textContent="☆ 收藏";load();
};
const code=location.hash.slice(1);
history.replaceState(null,"",location.pathname);
if (/^\d{8}$/.test(code)) connect(code); else catalog();
