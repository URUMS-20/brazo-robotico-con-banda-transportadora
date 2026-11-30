const el = id => document.getElementById(id);
const video = el("video");
const slots = [
  ["above","Sobre el cubo al final","Deja espacio para bajar con la pinza abierta."],
  ["pick","Agarre al final","Coloca la pinza sobre el cubo y guarda la posición con la pinza cerrada."],
  ["lift","Subida con el cubo (opcional)","Punto intermedio después de agarrar, para subir sin rozar la banda. Si no eliges, vuelve a «Sobre el cubo»."],
  ["clear","Sobre el destino","Guarda la postura elevada para entrar al depósito."],
  ["drop","Soltar fuera de la banda","Guarda el punto donde dejas la pieza."],
  ["retreat","Salida (opcional)","Hacia dónde se retira el brazo al terminar. Si no eliges, vuelve a «Sobre el destino»."]
];
const optional=new Set(["lift","retreat"]);
let state={}, zones={}, selected={}, marking=null, owned="", message="", loaded=false;
async function req(path, body) {
  const r=await fetch(path,body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{cache:"no-store"});
  const data=await r.json();
  if(!r.ok) throw new Error(data.error || "Error de comunicación.");
  return data;
}
const api = body => req("/api/celda",body);
function bind(id,fn) { el(id).onclick=async()=>{
  try { message=""; await fn(); } catch(e){ message=e.message; el("celEstado").textContent=message; }
}; }
function drawZones() {
  el("celZones").textContent = [
    zones.roi ? "Entrada marcada" : "Entrada sin marcar (opcional)",
    zones.end_zone ? "Final marcado" : "Falta marcar final"
  ].join(" · ");
}
function setMarking(v){
  marking=v;
  document.body.classList.toggle("marcando",Boolean(v));      // oculta la mini pantalla para que no tape la cámara
  video.classList.toggle("cel-select",Boolean(v));
}
addEventListener("keydown",e=>{
  if(e.key==="Escape"&&marking){setMarking(null);el("celVideoHint").textContent="Marcado cancelado.";}
});
async function mark(key,label,teaching=null) {
  const {camera}=await api();
  if(!camera || video.hidden || !video.naturalWidth) throw new Error("Enciende la cámara primero.");
  if(el("vistaRecorte").checked){
    el("vistaRecorte").checked=false;
    window.dispatchEvent(new Event("cambiar-vista-camara"));
    video.scrollIntoView({block:"center",behavior:"smooth"});
    el("celVideoHint").hidden=false;
    el("celVideoHint").textContent="Vista completa activada. Vuelve a pulsar Marcar o Enseñar.";
    return;
  }
  if(zones.camera&&!sameCam(zones.camera,camera)){
    if(teaching) throw new Error("La cámara cambió de resolución o de tipo desde que marcaste las zonas. Modifica la entrada y el final en el paso 1 y luego enseña el cubo.");
    zones={camera};
  }
  if(!zones.camera||JSON.stringify(zones.camera)!==JSON.stringify(camera)) zones.camera=camera;   // mismo cámara en otro puerto USB
  if(teaching&&!zones[key]) throw new Error("Primero marca la zona de "+(key==="roi"?"entrada":"final")+" en el paso 1.");
  setMarking({key,points:[],teaching});
  el("celVideoHint").hidden=false;
  el("celVideoHint").textContent=teaching?"Haz clic en el centro de la cara superior del cubo.":"Marca la primera esquina de " + label + ".";
  video.scrollIntoView({block:"center",behavior:"smooth"});
}
video.addEventListener("click",async e=>{
  if(!marking) return;
  const r=video.getBoundingClientRect();
  const scale=Math.min(r.width/video.naturalWidth,r.height/video.naturalHeight);
  const w=video.naturalWidth*scale,h=video.naturalHeight*scale;
  const p=[(e.clientX-r.left-(r.width-w)/2)/w,(e.clientY-r.top-(r.height-h)/2)/h];
  if(p.some(v=>v<0||v>1)) return;
  if(marking.teaching){
    const {key,teaching}=marking;
    if(marking.busy) return;
    marking.busy=true;
    try{
      if(!zones[key]) throw new Error("Falta marcar la zona de "+(key==="roi"?"entrada":"final")+" en el paso 1.");
      await api({action:"teach_cube",label:teaching,zone:key==="roi"?"take":"end",area:zones[key],camera:zones.camera,center:p});
      setMarking(null);
      el("celVideoHint").textContent="Muestra guardada.";
    }catch(e){
      // Sigue activo: corrige el punto y vuelve a hacer clic sin pulsar Enseñar otra vez (Esc cancela).
      if(marking) marking.busy=false;
      el("celVideoHint").textContent=e.message+" · Haz clic otra vez en el cubo (Esc para cancelar).";
    }
    return;
  }
  marking.points.push(p);
  if(marking.points.length===1){el("celVideoHint").textContent="Marca la esquina opuesta.";return;}
  const [a,b]=marking.points;
  const rect=[Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])];
  const {key}=marking;
  setMarking(null);
  try{
    await api({action:"simple_preview",...zones,[key]:rect});
    zones[key]=rect;
    el("celVideoHint").textContent="Zona marcada. Vuelve al panel para guardar.";
    drawZones();
  }catch(e){el("celVideoHint").textContent=e.message;}

});
async function refreshPoses() {
  const {poses}=await req("/api/poses");
  for(const [key] of slots) {
    const select=el("pose-"+key);
    select.replaceChildren(new Option(optional.has(key)?"Sin posición extra":"Elige posición",""),...poses.map(p=>new Option(p.nombre,p.id)));
    select.value=selected[key] ?? "";
  }
  return poses;
}
for(const [key,label,desc] of slots){
  const box=document.createElement("div");
  const heading=document.createElement("label");
  heading.htmlFor="pose-"+key;
  heading.textContent=label;
  const description=document.createElement("p");
  description.textContent=desc;
  const select=document.createElement("select");
  select.id="pose-"+key;
  select.onfocus=()=>refreshPoses().catch(()=>{});
  select.onchange=()=>{selected[key]=select.value;};
  const capture=document.createElement("button");
  capture.id="capture-"+key;
  capture.type="button";
  capture.className="sec chico";
  capture.textContent="Guardar postura actual";
  const view=document.createElement("button");
  view.id="view-"+key;
  view.type="button";
  view.className="sec chico";
  view.textContent="Ver movimiento";
  box.append(heading,description,select,capture,view);
  el("celPoseSlots").append(box);
  bind(capture.id,async()=>{
    await api({action:"capture"});
    const {poses}=await req("/api/poses",{nombre:label});
    selected[key]=poses.at(-1).id;
    await refreshPoses();
    message="Postura guardada: " + label;
  });
}
for(const [key] of slots)
  bind("view-"+key,async()=>{
    owned=(await api({action:"preview_move",slot:key,...selected})).cycle;
    verGemelo();
  });
bind("celRoi",()=>mark("roi","la zona del cubo"));
bind("celEndZone",()=>mark("end_zone","la zona final del conveyor"));
const sameCam=(a,b)=>{
  try{
    const kind=c=>c[0]==="sintetica"||c[0]==="telefono"?c[0]:"usb";
    return kind(a)===kind(b)&&a[2][0]===b[2][0]&&a[2][1]===b[2][1];
  }catch{return false;}
};
const DEFAULT_CUBES=["ROJO","VERDE","AZUL","AMARILLO"].flatMap(c=>[5,7].map(t=>c+"_"+t));
const canon=t=>t.trim().replace(/[\s_-]+/g,"_").toUpperCase().replace(/(\d)_?CM$/,"$1");
function cubeChoice(){
  const v=el("cubeSelect").value;
  return v==="__nuevo"?el("cubeName").value:v;
}
function teach(key,label,forced=null){
  const model=forced||cubeChoice().trim();
  if(!/^[A-Za-z0-9_ -]{1,40}$/.test(model)) throw new Error("Elige un cubo de la lista o escribe un nombre con letras y números, por ejemplo morado-5cm.");
  if(!zones[key]) throw new Error("Primero marca la zona de "+(key==="roi"?"entrada":"final")+" (paso 1).");
  return mark(key,label,canon(model));
}
let cubeOptionsKey="";
function cubeSelectView(profiles){
  const names=[...new Set([...DEFAULT_CUBES,...Object.keys(profiles)])];
  const key=names.join("|");
  if(key===cubeOptionsKey) return;
  cubeOptionsKey=key;
  const keep=el("cubeSelect").value;
  el("cubeSelect").replaceChildren(...names.map(n=>new Option(n.replace("_"," ")+(profiles[n]?"":" (sin enseñar)"),n)),new Option("Otro cubo nuevo…","__nuevo"));
  if([...el("cubeSelect").options].some(o=>o.value===keep)) el("cubeSelect").value=keep;
}
el("cubeSelect").onchange=()=>{el("cubeName").hidden=el("cubeSelect").value!=="__nuevo";};
bind("teachTake",()=>teach("roi","la cara superior del cubo en la entrada"));
bind("teachEnd",()=>teach("end_zone","la cara superior del cubo al final"));
let renderedProfiles="";
function profilesView(config){
  const profiles=config.profiles||{};
  const fingerprint=JSON.stringify([profiles,zones.camera,state.active]);
  cubeSelectView(profiles);
  if(fingerprint===renderedProfiles) return;
  renderedProfiles=fingerprint;
  const ready=p=>Boolean(p&&zones.camera&&sameCam(p.camera,zones.camera));
  const names=[...new Set([...DEFAULT_CUBES,...Object.keys(profiles)])];
  el("cubeProfiles").replaceChildren(...names.map(label=>{
    const p=profiles[label]||{};
    const row=document.createElement("li");
    const text=document.createElement("span");
    const take=ready(p.take),end=ready(p.end);
    text.textContent=label.replace("_"," ")+" cm · entrada "+(take?"✓":p.take?"pendiente (otra cámara)":"opcional")+
      " · final "+(end?"✓":p.end?"pendiente (otra cámara)":"pendiente")+" ";
    row.append(text);
    const add=(txt,fn,disabled=false)=>{
      const b=document.createElement("button");
      b.className="sec chico";b.type="button";b.textContent=txt;b.disabled=disabled||state.active;
      b.onclick=async()=>{try{message="";await fn();}catch(e){message=e.message;el("celEstado").textContent=e.message;}};
      row.append(b);
    };
    add(take?"Reconfigurar entrada":"Enseñar entrada",()=>teach("roi","la cara superior del cubo en la entrada",label));
    add(end?"Reconfigurar final":"Enseñar final",()=>teach("end_zone","la cara superior del cubo al final",label));
    if(profiles[label]) add("Quitar",()=>api({action:"remove_cube",label}));
    return row;
  }));
}
bind("celSave",async()=>{
  const n=id=>el(id).valueAsNumber;
  await api({action:"simple_save",...zones,...selected,arm:n("celArm"),belt:n("celBelt"),
    timeout:n("celWait"),belt_timeout:n("celBeltWait"),belt_start:n("celBeltStart"),direction:Number(el("celDirection").value)});
  el("vistaRecorte").checked=true;
  window.dispatchEvent(new Event("cambiar-vista-camara"));
  message="Preparación guardada.";
});
bind("celRun",async()=>{
  if(confirm("El brazo se moverá cuando llegue el cubo. Confirma que el recorrido está despejado.")){
    irACamara();
    owned=(await api({action:"start",simulation:false})).cycle;
  }
});
bind("celDemo",async()=>{
  owned=(await api({action:"demo"})).cycle;
  verGemelo();
});
bind("celCubo",async()=>{
  await api({action:"virtual_cube",on:!state.live?.cube?.virtual,name:el("celCuboTipo").value});
});
el("celCuboTipo").onchange=async()=>{
  if(state.live?.cube?.virtual) try{await api({action:"virtual_cube",on:true,name:el("celCuboTipo").value});}catch{}
};
let cubeKey="";
function cubeOptions(){
  const names=Object.keys(state.config?.profiles||{});
  const presets=[];
  for(const c of ["ROJO","VERDE","AZUL","AMARILLO"]) for(const t of [5,7]) presets.push(c+"_"+t);
  const key=names.join("|");
  if(key===cubeKey) return;
  cubeKey=key;
  const keep=el("celCuboTipo").value;
  el("celCuboTipo").replaceChildren(
    ...names.map(n=>new Option("Registrado: "+n,n)),
    ...presets.map(n=>new Option(n.replace("_"," ")+" cm",n)));
  el("celCuboTipo").prepend(new Option("🎲 Aleatorio (mis cubos registrados)","__ALEATORIO__"));
  el("celCuboTipo").value=[...el("celCuboTipo").options].some(o=>o.value===keep)?keep:"__ALEATORIO__";
}
bind("celBeltTest",async()=>{
  if(confirm("El conveyor girará durante dos segundos. Confirma que está despejado."))
    await api({action:"test_belt",power:el("celBeltStart").valueAsNumber,direction:Number(el("celDirection").value)});
});
el("vistaRecorte").onchange=()=>{
  setMarking(null);
  window.dispatchEvent(new Event("cambiar-vista-camara"));
};
let ignoredCycle="";
el("celCerrarDemo").onclick=()=>{ignoredCycle=state.cycle;showSim(state);};
function showSim(s){
  const live=s.live;
  const sim=Boolean(s.cycle!==ignoredCycle&&s.simulation&&s.sim_layout&&s.sim_angles);
  const phys=Boolean(!sim&&s.active&&!s.simulation&&live&&s.cycle!==ignoredCycle);
  el("simConveyor").hidden=!(sim||phys);
  el("gemeloModo").textContent=sim?"Simulación · recorrido ilustrativo":
    phys?"En vivo · brazo, banda y cubo reales vinculados":
    live?.camera?"En vivo · brazo del ESP32 y cubo de la cámara":"Posición reportada por el ESP32";
  window.dispatchEvent(new CustomEvent("gemelo-ciclo",{detail:sim?s:null}));
  if(phys){
    const x=live.cube?live.cube.x:null;
    const pct=live.piece==="banda"&&x!=null?Math.round(Math.max(0,Math.min(1,(.32+x)/.32))*100):
      live.piece==="banda"?0:100;
    el("simTrack").style.setProperty("--avance",pct+"%");
    el("simCube").hidden=!(live.piece==="banda"&&live.cube);
    el("simPathNote").textContent=live.phase==="error"?live.detail:
      live.phase==="esperando cubo en la entrada"?(live.cube&&live.cube.where==="entrada"?"Cámara: "+live.cube.name.replace("_"," ")+" cm en la entrada · arrancando":"Esperando cubo en la zona de entrada"):
      live.phase==="banda"?"Conveyor real en marcha · "+(live.cube?live.cube.name.replace("_"," ")+" cm · ":"")+pct+" % del recorrido"+(live.cube?.where==="en camino"?" (calculado)":""):
      live.piece==="destino"?"Cubo colocado en el móvil":
      live.piece==="pinza"?"Cubo en la pinza (brazo real)":
      live.phase==="terminado"?"Ciclo terminado":live.phase||"Preparando";
    return;
  }
  if(!sim)return;
  const pct=Math.round((s.sim_progress||0)*100);
  el("simTrack").style.setProperty("--avance",pct+"%");
  el("simCube").hidden=s.sim_piece!=="banda";
  el("simPathNote").textContent=s.phase==="cubo en la entrada"?"Cubo "+String(s.detail).replace("_"," ")+" cm detectado en la entrada":
    s.phase==="banda"?"Conveyor en marcha · "+pct+" %":
    s.phase==="terminado"?(s.sim_layout.feed_first?"Cubo retirado · conveyor detenido":"Cubo en la zona final · conveyor detenido"):
    s.phase==="error"?s.detail:s.sim_piece==="pinza"?"Cubo en la pinza":"Preparando la transferencia";
}
bind("celSim",async()=>{owned=(await api({action:"start",simulation:true})).cycle;verGemelo();});
const maxCubos=()=>Math.max(0,Math.min(500,Math.floor(el("celMaxCubos").valueAsNumber||0)));
bind("celSimLoop",async()=>{owned=(await api({action:"start",simulation:true,loop:true,limit:maxCubos()})).cycle;verGemelo();});
bind("celLoop",async()=>{
  if(confirm("El brazo repetirá el ciclo con cada cubo que pongas en la entrada, hasta que pulses Detener. Confirma que el recorrido está despejado.")){
    irACamara();
    owned=(await api({action:"start",simulation:false,loop:true,limit:maxCubos()})).cycle;
  }
});
bind("celStop",()=>api({action:"stop"}));
bind("celTestEnd",()=>api({action:"test_end"}));
async function poll(){
  try{
    if(owned) try{await api({action:"live",cycle:owned});} catch{owned="";}
    state=await api();
    if(!loaded){
      const c=state.config;
      if(c.simple){
        zones={roi:c.roi,end_zone:c.end_zone,camera:c.camera}; selected={...c.ids};
        el("vistaRecorte").checked=true;
        window.dispatchEvent(new Event("cambiar-vista-camara"));
      }
      for(const [id,k] of [["celArm","arm"],["celBelt","belt"],["celBeltStart","belt_start"],["celWait","timeout"],["celBeltWait","belt_timeout"]])
        if(c[k]!=null) el(id).value=c[k];
      el("celDirection").value=String(c.belt_direction??-1);
      await refreshPoses();
      drawZones();
      loaded=true;
    }
    profilesView(state.config);
    showSim(state);
    const diag=state.belt_diag;
    el("celDemo").disabled=state.active;
    el("celBeltTest").disabled=state.active||!diag?.real||!diag.available||Boolean(diag.requested||diag.pwm);
    el("celBeltDiag").textContent=!diag?.real?"ESP32 físico sin conexión. Usa la demo para probar el flujo.":
       !diag.available?"El ESP32 no reporta control de banda. Revisa el firmware.":
       diag.testing?"Prueba en curso · PWM reportado "+diag.pwm+" %":
       "PWM reportado "+diag.pwm+" %"+(diag.requested&&!diag.pwm?" · esperando confirmación":"");
    cubeOptions();
    el("celCubo").disabled=state.active;
    el("celCuboTipo").disabled=state.active;
    for(const [key] of slots) el("view-"+key).disabled=state.active;
    const vc=state.live?.cube;
    if(vc?.virtual&&!vc.random&&[...el("celCuboTipo").options].some(o=>o.value===vc.name)&&document.activeElement!==el("celCuboTipo")) el("celCuboTipo").value=vc.name;
    el("celCubo").textContent=state.live?.cube?.virtual?"Quitar cubo virtual":"Colocar cubo virtual";
    el("celSim").disabled=state.active || !state.config.simple;
    el("celRun").disabled=el("celLoop").disabled=el("celSimLoop").disabled=state.active;
    el("celMaxCubos").disabled=state.active;
    el("celSimLoop").disabled=state.active||!state.config.simple;
    el("celContador").textContent=(state.active&&state.loop)||state.count?
      "Cubos pasados: "+state.count+(state.limit?" de "+state.limit:"")+(state.active&&state.loop?" · ciclo continuo (Detener para terminar)":""):"";
    el("teachTake").disabled=el("teachEnd").disabled=el("cubeSelect").disabled=state.active;
    el("celStop").disabled=!state.active;
    el("celSave").disabled=state.active;
    el("celTestEnd").hidden=true;
    el("celEstado").textContent=[state.phase==="esperando móvil"?"Esperando cubo quieto":state.phase,
      state.detail,state.active?state.vision_hint:"",message].filter(Boolean).join(" · ");
    const cam=document.getElementById("camCiclo");
    if(cam){
      const live=state.live?.cube;
      const seen=live&&!live.virtual?"Cubo visto: "+live.name.replace("_"," ")+" cm ("+(live.where||"")+")":"";
      const hay=state.active||state.phase==="error"||state.phase==="terminado"||message;
      cam.textContent=hay?["Ciclo: "+(state.phase==="esperando móvil"?"esperando cubo quieto":state.phase),
        state.detail,state.active?state.vision_hint:"",seen,state.count?state.count+" cubos pasados":"",message?"⚠ "+message:""].filter(Boolean).join(" · "):"";
      cam.classList.toggle("error-ciclo",state.phase==="error"||Boolean(message));
    }
    const obs=state.dock_status;
    const final=state.profile_diag?.end;
    el("celObs").textContent=!obs?.fresh ? "Sin imagen reciente de la cámara." :
      obs.end ? "Cubo reconocido al final." :
      !zones.end_zone ? "Marca el final de banda." :
      !final?.profiles ? "Enseña un cubo al final con esta cámara y zona." :
      !final.color ? "No se ve el color enseñado al final. Revisa luz o vuelve a enseñar la muestra." :
      !final.shape ? "Se ve el color, pero la cara no está separada del fondo o se ve irregular." :
      !final.size ? "Se ve una cara del color enseñado, pero su tamaño no coincide." :
      "El cubo está recortado por el borde. Amplía el recuadro final.";

  }catch(e){el("celEstado").textContent=e.message;}
  finally{setTimeout(poll,650);}
}
document.querySelector('.brazo-nav a[href="#esp-now"]').onclick=()=>{el("esp-now").open=true;};
poll();

/* ---------- Mini pantalla del gemelo ---------- */
const panelGemelo=document.querySelector(".gemelo");
const guardar=(k,v)=>{try{localStorage.setItem(k,v);}catch{}};
const leer=k=>{try{return localStorage.getItem(k);}catch{return null;}};
function flotar(on){
  panelGemelo.classList.toggle("flotante",on);
  if(!on){panelGemelo.style.left=panelGemelo.style.top="";panelGemelo.style.right=panelGemelo.style.bottom="";}
  el("btnMiniGemelo").textContent=on?"⤓ Fijar en la página":"⧉ Mini pantalla";
  guardar("gemeloFlotante",on?"1":"0");
}
/** Al arrancar un ciclo físico: sube a la cámara para ver qué detecta; el gemelo queda a la vista o flotante. */
function irACamara(){
  document.getElementById("camara").scrollIntoView({behavior:"smooth",block:"start"});
  setTimeout(verGemelo,900);
}
/** Al iniciar un ciclo: si el gemelo no está a la vista, aparece como mini pantalla. */
function verGemelo(){
  const r=panelGemelo.getBoundingClientRect();
  const visible=r.top<innerHeight-120&&r.bottom>140;
  if(!visible&&!panelGemelo.classList.contains("flotante")) flotar(true);
}
el("btnMiniGemelo").onclick=()=>flotar(!panelGemelo.classList.contains("flotante"));
el("btnGrandeGemelo").onclick=()=>{
  panelGemelo.classList.toggle("grande");
  guardar("gemeloGrande",panelGemelo.classList.contains("grande")?"1":"0");
};
if(leer("gemeloGrande")==="1") panelGemelo.classList.add("grande");
if(leer("gemeloFlotante")==="1") flotar(true);
// Arrastrar la mini pantalla desde su barra de título
panelGemelo.querySelector(".panel-top").addEventListener("pointerdown",e=>{
  if(!panelGemelo.classList.contains("flotante")||e.target.closest("button"))return;
  const r=panelGemelo.getBoundingClientRect(), dx=e.clientX-r.left, dy=e.clientY-r.top;
  const mover=ev=>{
    panelGemelo.style.right=panelGemelo.style.bottom="auto";
    panelGemelo.style.left=Math.max(0,Math.min(innerWidth-r.width,ev.clientX-dx))+"px";
    panelGemelo.style.top=Math.max(56,Math.min(innerHeight-60,ev.clientY-dy))+"px";
  };
  const soltar=()=>{removeEventListener("pointermove",mover);removeEventListener("pointerup",soltar);};
  addEventListener("pointermove",mover);addEventListener("pointerup",soltar);
});
