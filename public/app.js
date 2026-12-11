'use strict';

const byId = id => document.getElementById(id);
const palette = ['#8ee8c4','#9dbdf7','#c2a0e9','#ffac77','#f4da70','#ff9cac','#78dce8','#bfdf88'];
const assignedColors = new Map();
const sensors = {
  hotspot: {label:'Die hotspot',unit:'°C',precision:1},
  core: {label:'GPU average',unit:'°C',precision:1},
  vram: {label:'VRAM temperature',unit:'°C',precision:1},
  gpu_clock_mhz: {label:'GPU clock',unit:'MHz',precision:0},
  memory_clock_mhz: {label:'VRAM clock',unit:'MHz',precision:0}
};
const clock = new Intl.DateTimeFormat(undefined,{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const axisClock = new Intl.DateTimeFormat(undefined,{hour:'2-digit',minute:'2-digit',hour12:false});
const number = v => typeof v === 'number' && Number.isFinite(v);
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = (v, decimals=0) => number(v) ? v.toFixed(decimals) : '—';
const state = {data:null,history:[],inventory:new Map(),sensor:'hotspot',slot:'all',range:5,offset:0,failed:false,hover:null,chart:null};
const canvas = byId('chart');
const icons = {
  thermometer:'<path d="M10 13.5V5a3 3 0 0 1 6 0v8.5a5 5 0 1 1-6 0Z"/><path d="M13 8v8"/><circle cx="13" cy="18" r="1"/>',
  activity:'<path d="M2 12h5l3-8 4 16 3-8h5"/>',bolt:'<path d="m13 2-9 12h7l-1 8 10-13h-8l1-7Z"/>'
};
document.querySelectorAll('[data-icon]').forEach(el=>{
  el.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'+icons[el.dataset.icon]+'</svg>';
});

function setText(id,value){byId(id).textContent=value;}
// Keep recently seen positions in the selector and cards when a sample is partial.
// PCI addresses are stable independently of the name the client gives a slot.
function loadHistory(samples){
  const inventory=new Map(), history=[];
  const ordered=samples.filter(s=>s&&number(s.ts)&&Array.isArray(s.gpus)).sort((a,b)=>a.ts-b.ts);
  for(const sample of ordered){
    const devices=new Map();
    for(const gpu of sample.gpus){
      if(!gpu||typeof gpu!=='object')continue;
      const bus=typeof gpu.bus==='string'?gpu.bus.trim():'';
      const slot=typeof gpu.slot==='string'?gpu.slot.trim():'';
      const uuid=typeof gpu.uuid==='string'?gpu.uuid.trim():'';
      const id=bus?'pci:'+bus.toLowerCase():uuid?'uuid:'+uuid:slot?'slot:'+slot:null;
      if(!id)continue;
      const label=slot||(bus?'PCI '+bus:uuid);
      devices.set(id,{...gpu,id});
      inventory.set(id,{id,label,bus,serial:gpu.serial,uuid});
    }
    history.push({...sample,gpus:[...devices.values()],devices});
  }
  const counts=new Map();
  for(const device of inventory.values())counts.set(device.label,(counts.get(device.label)||0)+1);
  const orderedDevices=[...inventory.values()].sort((a,b)=>a.label.localeCompare(b.label,undefined,{numeric:true})||a.id.localeCompare(b.id));
  for(const device of orderedDevices){
    if(counts.get(device.label)>1)device.label+=' · '+(device.bus||device.uuid);
    if(!assignedColors.has(device.id)){
      const i=assignedColors.size;
      assignedColors.set(device.id,palette[i]??'hsl('+Math.round((i*137.508)%360)+' 64% 73%)');
    }
    device.color=assignedColors.get(device.id);
  }
  state.history=history;
  state.inventory=new Map(orderedDevices.map(device=>[device.id,device]));
}
function statusFor(gpu){
  if(!gpu)return ['unknown','No reading'];
  if(gpu.hw_thermal === true)return ['danger','HW slowdown'];
  if(gpu.sw_thermal === true)return ['warn','SW slowdown'];
  if(gpu.recent_thermal === true)return ['warn','Recent throttling'];
  if(gpu.hw_thermal === false && gpu.sw_thermal === false)return ['ok','No slowdown'];
  return ['unknown','Status unknown'];
}
function card(device,gpu,peak){
  const [color,status]=statusFor(gpu);
  const pct=fmt(gpu?.util),watts=fmt(gpu?.watts);
  return '<article class="card '+(!gpu?'missing':color==='danger'?'danger':color==='warn'?'warm':'')+'">'
    +'<div class="card-head"><h3>'+escape(device.label)+'</h3><span class="chip '+color+'"><i></i>'+status+'</span></div>'
    +'<p class="serial">S/N '+escape(device.serial||'—')+'</p>'
    +'<div class="primary-sensor"><div class="sub-title">Die hotspot</div><div class="hero-reading">'+fmt(gpu?.hotspot,1)+'<small>°C</small></div>'
    +'<div class="recent-peak">15 min peak <b>'+fmt(peak,1)+' °C</b></div></div>'
    +'<div class="secondary"><div><span class="sub-title">GPU average</span><span class="reading">'+fmt(gpu?.core,1)+' <small>°C</small></span></div><div><span class="sub-title">VRAM</span><span class="reading">'+fmt(gpu?.vram,1)+' <small>°C</small></span></div></div>'
    +'<div class="clock-readings"><div><span class="sub-title">GPU clock</span><span class="reading">'+fmt(gpu?.gpu_clock_mhz)+' <small>MHz</small></span></div><div><span class="sub-title">VRAM clock</span><span class="reading">'+fmt(gpu?.memory_clock_mhz)+' <small>MHz</small></span></div></div>'
    +'<div class="card-power"><span>Power <b>'+watts+' W</b></span><span>Load <b>'+pct+'%</b></span></div><div class="bus">PCI '+escape(device.bus||'—')+'</div></article>';
}
function recentPeaks(after){
  const peaks=new Map();
  for(const sample of state.history){
    if(sample.ts<after)continue;
    for(const gpu of sample.gpus){
      if(number(gpu.hotspot))peaks.set(gpu.id,Math.max(peaks.get(gpu.id)??-Infinity,gpu.hotspot));
    }
  }
  return peaks;
}
function updateReadings(){
  const latest=state.history.at(-1),now=Date.now()/1000+state.offset;
  const reported=latest?.gpus??[];
  const stale=!latest||now-latest.ts>Math.max(8,(state.data?.interval||2)*3);
  const disconnected=Boolean(state.failed||latest?.error||stale);
  const connection=byId('connection');
  const inventory=[...state.inventory.values()];
  let label='Live';
  if(state.failed)label='Disconnected';
  else if(latest?.error)label='Sensor error';
  else if(!latest)label=state.data?'Waiting':'Connecting';
  else if(stale)label='Stale';
  else if(!reported.length)label='No GPU readings';
  connection.className='status-pill '+(label==='Live'?'live':['Waiting','Connecting'].includes(label)?'':'problem');
  if(connection.lastElementChild.textContent!==label)connection.lastElementChild.textContent=label;
  const interval=state.data?.interval,select=byId('slot-select');
  const options=[{id:'all',label:'All GPUs'},...inventory];
  if(select.options.length!==options.length || options.some((opt,i)=>select.options[i].value!==opt.id||select.options[i].text!==opt.label)){
    select.replaceChildren(...options.map(opt=>new Option(opt.label,opt.id)));
    if(!state.inventory.has(state.slot))state.slot='all';
    select.value=state.slot;
  }
  select.disabled=inventory.length===0;
  setText('host-info',state.data?(state.data.hostname||'GPU host')+'  ·  '+(number(interval)?'Sampled every '+interval+' seconds':'Live GPU sensors'):'Connecting to GPU sensors…');
  setText('sample-time',latest?clock.format(new Date(latest.ts*1000)):'—');
  byId('sample-time').title=latest?new Date(latest.ts*1000).toLocaleString():'';
  let warning='';
  if(state.failed)warning='Connection lost. Latest available samples are shown. Reconnecting…';
  else if(latest?.error)warning=String(latest.error);
  else if(stale&&latest)warning='Waiting for a fresh sensor sample. The latest available values are shown.';
  else if(latest && reported.length<inventory.length)warning='Some GPUs did not report in the latest sample.';
  const notice=byId('notice');notice.hidden=!warning;notice.textContent=warning;
  const measured=reported.filter(g=>number(g.hotspot));
  const hottest=measured.reduce((a,b)=>!a||a.hotspot<b.hotspot?b:a,null);
  setText('highest',fmt(hottest?.hotspot,1));setText('highest-unit',hottest?'°C':'');setText('highest-slot',hottest?state.inventory.get(hottest.id).label:'');
  const alerts=reported.filter(g=>g.hw_thermal===true).map(g=>state.inventory.get(g.id).label);
  const allGood=reported.length>0 && inventory.length===reported.length && reported.every(g=>g.hw_thermal===false);
  const hw=byId('hw-state');hw.className='metric-value status-value '+(alerts.length?'alert':allGood?'ok':'unknown');
  hw.innerHTML='<i class="indicator"></i>'+(!reported.length?'—':alerts.length?'Active':allGood?'None reported':'Incomplete')+(alerts.length?'<span class="detail">'+alerts.map(escape).join(', ')+'</span>':'');
  const watts=reported.map(g=>g.watts);
  const total=watts.length>0&&watts.length===inventory.length&&watts.every(number)?watts.reduce((a,b)=>a+b,0):null;
  setText('power-total',number(total)?Math.round(total).toLocaleString():'—');setText('power-unit',number(total)?'W':'');
  setText('report-count',inventory.length?reported.length+' / '+inventory.length+' reporting':'');
  const peaks=recentPeaks((latest?.ts||now)-900);
  const emptyMessage=latest?'No GPU readings available':'Waiting for GPU telemetry…';
  byId('slots').innerHTML=inventory.length
    ?inventory.map(device=>card(device,latest?.devices.get(device.id),peaks.get(device.id))).join('')
    :'<p class="empty-inventory">'+emptyMessage+'</p>';
  document.title=(alerts.length&&!disconnected?'Thermal slowdown · ':'')+'GPU thermal monitor · BIZON';
}
function activeSeries(){return state.slot==='all'?[...state.inventory.keys()]:[state.slot];}
function drawChart(){
  const {width,height}=canvas.getBoundingClientRect();
  if(width<5||height<5)return;
  const dpr=window.devicePixelRatio||1;
  const w=Math.round(width*dpr),h=Math.round(height*dpr);
  if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;}
  const ctx=canvas.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,width,height);
  const end=state.history.at(-1)?.ts??Date.now()/1000+state.offset, start=end-state.range*60;
  const samples=state.history.filter(s=>s.ts>=start&&s.ts<=end);
  const slots=activeSeries(),values=[];
  const series=new Map(slots.map(slot=>[slot,[]]));
  for(const s of samples){
    for(const name of slots){
      const gpu=s.devices.get(name);
      const value=gpu?.[state.sensor];
      series.get(name).push({ts:s.ts,value:number(value)?value:null});
      if(number(value))values.push(value);
    }
  }
  const metric=sensors[state.sensor];
  const isClock=metric.unit==='MHz';
  const min=values.length?Math.min(...values):(isClock?0:30);
  const max=values.length?Math.max(...values):(isClock?1000:80);
  const pad=isClock?Math.max(25,(max-min)*0.05,max*0.01):4;
  const lower=Math.max(0,min-pad),upper=max+pad;
  const desiredTick=(upper-lower)/4;
  const magnitude=10**Math.floor(Math.log10(Math.max(1,desiredTick)));
  const step=[1,2,5,10].find(n=>n*magnitude>=desiredTick)??10;
  const tick=isClock?step*magnitude:((upper-lower)>=70?20:10);
  const lo=Math.max(0,Math.floor(lower/tick)*tick);
  const hi=Math.max(lo+2*tick,Math.ceil(upper/tick)*tick);
  const x0=isClock?72:46,x1=width-10,y0=12,y1=height-25;
  const toX=t=>x0+(t-start)/(end-start)*(x1-x0),toY=v=>y1-(v-lo)/(hi-lo)*(y1-y0);
  ctx.font='10px "SFMono-Regular", Consolas, monospace';ctx.textAlign='right';ctx.textBaseline='middle';
  for(let y=lo;y<=hi;y+=tick){
    const at=Math.round(toY(y))+.5;ctx.strokeStyle='#323b40';ctx.lineWidth=1;ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x0,at);ctx.lineTo(x1,at);ctx.stroke();
    ctx.fillStyle='#99a9ae';ctx.fillText(y+' '+metric.unit,x0-8,at);
  }
  ctx.setLineDash([]);ctx.textBaseline='alphabetic';
  const divisions=width>600?5:3;
  for(let i=0;i<=divisions;i++){
    const stamp=start+(end-start)*i/divisions;ctx.textAlign=i===0?'left':i===divisions?'right':'center';ctx.fillStyle='#99a9ae';
    const label=state.range===1?clock.format(new Date(stamp*1000)):axisClock.format(new Date(stamp*1000));
    ctx.fillText(label,toX(stamp),height-4);
  }
  for(const [slot,points] of series){
    ctx.strokeStyle=state.inventory.get(slot).color;ctx.fillStyle=ctx.strokeStyle;ctx.lineWidth=2.15;ctx.lineJoin='round';ctx.lineCap='round';ctx.beginPath();
    let previous=null;
    for(const p of points){
      if(p.value===null){previous=null;continue;}
      if(previous===null||p.ts-previous>Math.max(8,(state.data?.interval||2)*3))ctx.moveTo(toX(p.ts),toY(p.value));
      else ctx.lineTo(toX(p.ts),toY(p.value));
      previous=p.ts;
    }
    ctx.stroke();
    const last=points.at(-1);if(last&&number(last.value)){ctx.beginPath();ctx.arc(toX(last.ts),toY(last.value),3,0,Math.PI*2);ctx.fill();}
  }
  byId('chart-empty').hidden=values.length>0;
  const legend=slots.map(slot=>{
    const device=state.inventory.get(slot);
    return '<span class="legend-item"><i style="background:'+device.color+'"></i>'+escape(device.label)+'</span>';
  }).join('');
  if(byId('legend').innerHTML!==legend)byId('legend').innerHTML=legend;
  state.chart={samples,slots,x0,x1,start,end,toX,toY,ctx,y0,y1,width,height};
  updateTooltip();
}
function updateTooltip(){
  const plot=state.chart,tooltip=byId('tooltip');
  if(!plot||!number(state.hover)||!plot.samples.length){tooltip.hidden=true;return;}
  const target=plot.start+Math.max(0,Math.min(1,(state.hover-plot.x0)/(plot.x1-plot.x0)))*(plot.end-plot.start);
  const sample=plot.samples.reduce((a,b)=>Math.abs(a.ts-target)<=Math.abs(b.ts-target)?a:b);
  if(Math.abs(sample.ts-target)>Math.max(8,(state.data?.interval||2)*3)){tooltip.hidden=true;return;}
  const x=plot.toX(sample.ts),ctx=plot.ctx;
  ctx.strokeStyle='#8a999e';ctx.lineWidth=1;ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x,plot.y0);ctx.lineTo(x,plot.y1);ctx.stroke();ctx.setLineDash([]);
  tooltip.innerHTML='<div class="tooltip-time">'+escape(clock.format(new Date(sample.ts*1000)))+'</div>'+plot.slots.map(slot=>{
    const g=sample.devices.get(slot),v=g?.[state.sensor],device=state.inventory.get(slot);
    if(number(v)){ctx.beginPath();ctx.fillStyle=device.color;ctx.arc(x,plot.toY(v),3.5,0,Math.PI*2);ctx.fill();}
    const metric=sensors[state.sensor];
    const reading=number(v)?fmt(v,metric.precision)+' '+metric.unit:'—';
    return '<div class="tooltip-row"><span>'+escape(device.label)+'</span><b>'+reading+'</b></div>';
  }).join('');
  tooltip.hidden=false;tooltip.style.top='4px';tooltip.style.left=Math.max(0,Math.min(plot.width-tooltip.offsetWidth,x+10))+'px';
}
function configureChart(){
  for(const b of document.querySelectorAll('[data-sensor]'))b.setAttribute('aria-pressed',String(b.dataset.sensor===state.sensor));
  for(const b of document.querySelectorAll('[data-range]'))b.setAttribute('aria-pressed',String(+b.dataset.range===state.range));
  const metric=sensors[state.sensor];
  setText('chart-description',metric.label+' · '+metric.unit);
  setText('chart-empty','Waiting for '+metric.label.toLowerCase()+' readings');
  canvas.setAttribute('aria-label',metric.label+' history in '+(metric.unit==='MHz'?'megahertz':'degrees Celsius')+'. Use the left and right arrow keys to inspect samples.');
  state.hover=null;drawChart();
}
document.querySelectorAll('[data-sensor]').forEach(b=>b.addEventListener('click',()=>{state.sensor=b.dataset.sensor;configureChart();}));
document.querySelectorAll('[data-range]').forEach(b=>b.addEventListener('click',()=>{state.range=+b.dataset.range;configureChart();}));
byId('slot-select').addEventListener('change',e=>{state.slot=e.target.value;configureChart();});
canvas.addEventListener('pointermove',e=>{state.hover=e.clientX-canvas.getBoundingClientRect().left;drawChart();});
canvas.addEventListener('pointerleave',()=>{state.hover=null;drawChart();});
canvas.addEventListener('blur',()=>{state.hover=null;drawChart();});
canvas.addEventListener('keydown',e=>{
  if(!state.chart?.samples.length)return;
  if(e.key==='Escape'){state.hover=null;drawChart();return;}
  if(e.key!=='ArrowLeft'&&e.key!=='ArrowRight')return;
  e.preventDefault();
  const p=state.chart,s=p.samples,t=p.start+((state.hover??p.x1)-p.x0)/(p.x1-p.x0)*(p.end-p.start);
  let i=s.reduce((a,b,j)=>Math.abs(s[a].ts-t)<=Math.abs(b.ts-t)?a:j,0);
  i=Math.max(0,Math.min(s.length-1,i+(e.key==='ArrowLeft'?-1:1)));state.hover=p.toX(s[i].ts);drawChart();
});
let timer=0,inFlight=false;
async function refresh(){
  if(inFlight)return;
  clearTimeout(timer);inFlight=true;
  const controller=new AbortController(),abort=setTimeout(()=>controller.abort(),6500);
  try{
    const resp=await fetch('/api/telemetry',{cache:'no-store',signal:controller.signal});if(!resp.ok)throw new Error('HTTP '+resp.status);
    const data=await resp.json();if(!Array.isArray(data.history))throw new Error('Telemetry history unavailable');
    const now=Date.now()/1000;state.offset=number(data.now)?data.now-now:0;
    loadHistory(data.history);state.data=data;
    state.failed=false;
  }catch{state.failed=true;}
  finally{
    clearTimeout(abort);inFlight=false;updateReadings();drawChart();
    timer=setTimeout(refresh,document.hidden?8000:Math.max(1000,(state.data?.interval||2)*1000));
  }
}
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
new ResizeObserver(drawChart).observe(canvas.parentElement);
configureChart();updateReadings();refresh();
