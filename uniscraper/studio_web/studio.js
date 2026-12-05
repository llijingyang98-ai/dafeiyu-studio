const bridge=window.chrome.webview;
const pages=[["课程","课程","◉"],["收集箱","收集箱","✎"],["工作台","工作台","◇"],["抓取","新建采集","＋"],["结果","结果资料库","▦"],["收藏","网址收藏","☆"],["任务","批量队列","≡"],["定时","定时采集","◷"],["变化","内容变化","⇄"],["历史","采集历史","↶"],["统计","数据统计","▥"],["插件","插件管理","◇"],["市场","插件市场","⊞"],["教程","使用指南","?"],["设置","偏好设置","⚙"]];
const nav=document.querySelector("nav"), article=document.querySelector("#page");
let active="", seq=0, want="", painted=false, pendingFocus="", viewport;
const drafts=new Map(), scrolls=new Map(), signatures=new WeakMap();
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;}
function send(op,extra={}){bridge.postMessage({...extra,op,seq:++seq,page:extra.page||active});return seq;}
function navigate(page,focus=""){want=page;pendingFocus=focus;send("nav",{page});}
pages.forEach(([key,label,icon])=>{
    const group={"工作台":"我的空间","任务":"任务管理","插件":"扩展与帮助"}[key];
    if(group)nav.append(el("small","groupname",group));
    const b=el("button","");b.dataset.page=key;b.append(el("span","glyph",icon),document.createTextNode(label));
    b.onclick=()=>navigate(key);nav.append(b);
});
document.querySelector("#palette").onclick=()=>send("palette");
document.querySelector("#pet").onclick=()=>send("pet");
document.querySelector("#petStatus").onclick=()=>send("petStatus");
function resize(){if(viewport){document.body.style.width=viewport[0]/devicePixelRatio+"px";document.body.style.height=viewport[1]/devicePixelRatio+"px";}}
window.addEventListener("resize",resize);
function inputEvent(w,e){const val=e.value;drafts.set(w.id,{seq:send("set",{id:w.id,value:val}),value:val});}
function node(w,old){
    const signature=JSON.stringify(w);
    if(old && old.dataset.id===w.id && signatures.get(old)===signature)return old;
    let e;
    const dispatch=(op,extra={})=>send(op,{id:w.id,...extra});
    switch(w.kind){
    case "group":{
        e=old?.dataset.id===w.id?old:el("div");
        const grid=w.children.some(x=>x.grid),row=w.children.some(x=>["left","right"].includes(x.side));
        e.className="group "+(grid?"grid":row?"row":"column")+(w.card?" card":"");
        const previous=new Map(Array.from(e.children,ch=>[ch.dataset.id,ch]));
        let right=false;
        const kids=w.children.map(ch=>{
            const n=node(ch,previous.get(ch.id));
            n.style.flexGrow=ch.grow?"1":"";
            if(ch.grid){n.style.gridRow=String(ch.grid[0]);n.style.gridColumn=ch.grid[1]+" / span "+ch.grid[2];}
            if(ch.side==="right"&&!right){n.style.marginLeft="auto";right=true;}
            return n;
        });
        // Pack(side=right) places the first such child at the far right.
        if(row){
            const left=kids.filter((_,i)=>w.children[i].side!=="right");
            const rev=kids.filter((_,i)=>w.children[i].side==="right").reverse();
            rev.forEach((n,i)=>n.style.marginLeft=i===0?"auto":"");
            kids.splice(0,kids.length,...left,...rev);
        }
        kids.forEach((kid,i)=>{if(e.children[i]!==kid)e.insertBefore(kid,e.children[i]||null);});
        while(e.children.length>kids.length)e.lastChild.remove();
        break;}
    case "tabs":{
        e=old?.dataset.id===w.id?old:el("section","tabs");
        if(e.dataset.tab!==w.value){
            const bar=el("div","tabbar");
            for(const s of w.options){const b=el("button",s===w.value?"selected":"",s);b.onclick=()=>dispatch("tab",{value:s});bar.append(b);}
            e.replaceChildren(bar);e.dataset.tab=w.value;
        }
        const pane=node(w.children[0],e.children[1]);
        if(pane!==e.children[1])e.append(pane);
        break;}
    case "label":case "button":case "switch":
        e=el(w.kind==="label"?"div":"button",w.kind);
        if(w.image){const img=el("img");img.src=document.querySelector("aside img").src;img.width=w.image;img.alt="";e.append(img);}
        if(w.kind==="switch"){e.setAttribute("role","switch");e.setAttribute("aria-checked",String(w.value));e.append(el("i","track"));}
        e.append(document.createTextNode(w.text));
        if(w.kind!=="label")e.onclick=()=>dispatch("invoke");
        if(w.size)e.style.fontSize=Math.max(12,w.size)+"px";
        if(w.bold)e.style.fontWeight="700";
        break;
    case "input":case "textarea":{
        const reusable=old?.dataset.id===w.id;e=reusable?old:el(w.kind==="input"?"input":"textarea");
        if(w.kind==="input"){e.type=w.secret?"password":"text";e.placeholder=w.hint||"";}
        else e.style.height=Math.max(66,Math.min(310,w.height))+"px";
        const v=drafts.get(w.id)?.value??w.value;
        if(e.value!==v)e.value=v;
        e.oninput=()=>inputEvent(w,e);
        if(w.kind==="input")e.onkeydown=ev=>{if(ev.key==="Enter"&&!ev.isComposing&&!ev.ctrlKey)dispatch("enter");};
        break;}
    case "select":
        e=el("select");for(const v of new Set([w.value,...w.options])){const o=el("option","",v);o.value=v;e.append(o);}e.value=w.value;e.onchange=()=>dispatch("set",{value:e.value});break;
    case "progress":e=el("progress");e.max=1;e.value=w.value;break;
    case "chart":{
        e=el("canvas");e.width=640;e.height=170;const c=e.getContext("2d");
        for(const [type,p,color,text] of w.shapes){c.fillStyle=c.strokeStyle=color;if(type==="line"){c.beginPath();c.moveTo(p[0],p[1]);c.lineTo(p[2],p[3]);c.stroke();}else if(type==="rectangle")c.fillRect(p[0],p[1],p[2]-p[0],p[3]-p[1]);else{c.font="12px Microsoft YaHei UI";c.textAlign="center";c.fillText(text,p[0],p[1]);}}break;}
    case "table":{
        const rowsKey=JSON.stringify([w.headings,w.rows]);
        if(old?.dataset.id===w.id && old.rowsKey===rowsKey){
            e=old;e.selectedRows.clear();for(const id of w.value)e.selectedRows.add(id);
            for(const r of e.querySelectorAll("tbody tr"))r.classList.toggle("selected",e.selectedRows.has(r.dataset.row));
            break;
        }
        e=el("div","tablebox");e.tabIndex=0;const table=el("table"),head=table.createTHead().insertRow(),body=table.createTBody();
        for(const title of w.headings)head.append(el("th","",title));
        const selected=new Set(w.value);e.rowsKey=rowsKey;e.selectedRows=selected;
        for(const [id,cells] of w.rows){const r=body.insertRow();r.dataset.row=id;r.classList.toggle("selected",selected.has(id));
            for(const val of cells)r.append(el("td","",String(val)));}
        function choose(id,add){if(!add)selected.clear();if(add&&selected.has(id))selected.delete(id);else selected.add(id);
            for(const r of body.rows)r.classList.toggle("selected", selected.has(r.dataset.row));
            dispatch("select",{value:[...selected]});}
        body.onclick=ev=>{const r=ev.target.closest("tr");if(r)choose(r.dataset.row,w.multi&&(ev.ctrlKey||ev.metaKey));};
        body.ondblclick=ev=>{const r=ev.target.closest("tr");if(r)dispatch("open",{value:[r.dataset.row]});};
        body.oncontextmenu=ev=>{const r=ev.target.closest("tr");if(r){ev.preventDefault();dispatch("context",{value:[r.dataset.row]});}};
        e.onkeydown=ev=>{if(ev.key==="Enter")dispatch("open",{value:[...selected]});else if(["ArrowDown","ArrowUp"].includes(ev.key)&&body.rows.length){ev.preventDefault();const rows=[...body.rows],i=rows.findIndex(r=>selected.has(r.dataset.row));const r=rows[Math.min(rows.length-1,Math.max(0,i+(ev.key==="ArrowDown"?1:-1)))];choose(r.dataset.row,false);r.scrollIntoView({block:"nearest"});}};
        e.append(table);if(old){const x=old.scrollLeft,y=old.scrollTop;requestAnimationFrame(()=>{e.scrollTop=y;e.scrollLeft=x;});}break;}
    default: e=el("div");
    }
    e.dataset.id=w.id;
    if(w.bg)e.style.backgroundColor=w.bg;
    if(w.ink)e.style.color=w.ink;
    if("disabled" in e){if(w.kind==="textarea")e.readOnly=!!w.disabled;else e.disabled=!!w.disabled;}
    signatures.set(e,signature);return e;
}
bridge.addEventListener("message",({data:s})=>{
    if(Array.isArray(s)){viewport=s;resize();return;}
    if(s.error){const n=document.querySelector("#notice");n.hidden=false;n.textContent=s.error;setTimeout(()=>n.hidden=true,4000);return;}
    if(want && s.page!==want && s.revision<seq)return;
    if(want===s.page)want="";
    for(const [key,d] of drafts)if(d.seq<=s.revision)drafts.delete(key);
    const changed=s.page!==active;
    if(changed)scrolls.set(active,article.scrollTop);
    active=s.page;
    document.body.classList.toggle("dark",s.dark);
    const n=node(s.model,changed?null:article.firstElementChild);if(n!==article.firstElementChild)article.replaceChildren(n);
    if(changed)article.scrollTop=scrolls.get(active)||0;
    if(pendingFocus){article.querySelector("input")?.focus();pendingFocus="";}
    document.querySelector("#crumb").textContent="我的空间　/　"+active;
    document.querySelector("#version").textContent="UniScraper　"+s.version;
    document.querySelector("#petStatus").textContent=s.pet;
    for(const b of nav.querySelectorAll("button"))b.setAttribute("aria-current",String(b.dataset.page===active));
    if(!painted){painted=true;bridge.postMessage("painted");}
});
document.addEventListener("keydown",ev=>{
    if(ev.isComposing)return;
    const key=ev.key.toLowerCase(),edit=ev.target.matches("input,textarea,select");
    if(ev.ctrlKey&&key==="k"){ev.preventDefault();send("palette");}
    else if(ev.ctrlKey&&key==="l"){ev.preventDefault();navigate("抓取","input");}
    else if(ev.ctrlKey&&key==="f"){ev.preventDefault();navigate("结果","input");}
    else if(ev.ctrlKey&&key==="s"){ev.preventDefault();send("saveTemplate");}
    else if(ev.ctrlKey&&key==="enter"){ev.preventDefault();send("start");}
    else if(ev.ctrlKey&&/^[1-9]$/.test(key)){ev.preventDefault();navigate(pages[Number(key)-1][0]);}
    else if(key==="f1"){ev.preventDefault();navigate("教程");}
    else if(!edit&&active==="课程"&&["arrowleft","arrowright"].includes(key)){ev.preventDefault();send("week",{delta:key==="arrowleft"?-1:1});}
});
send("ready");
