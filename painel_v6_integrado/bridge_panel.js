// Optional, same-origin MobiLink CP timetable bridge. No cameras or OCR.
// Source V6 is preserved byte-for-byte in ../painel_v6_original/.
(function(){
  'use strict';
  const enabled = new URLSearchParams(location.search).get('mobilink')==='1';
  if(!enabled)return;
  let dataset=null;
  let lastError='';
  let lastDelivery='';
  const $=id=>document.getElementById(id);
  const clock=s=>{
    try{return new Intl.DateTimeFormat('pt-PT',{timeZone:'Europe/Lisbon',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(s))}
    catch{return '--:--'}
  };
  const safe=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function load(){
    try{
      const res=await fetch('/api/shared-schedule',{cache:'no-store'});
      if(!res.ok)throw new Error('API '+res.status);
      dataset=await res.json();lastError='';
      populate();
    }catch(e){dataset=null;lastError=e.message; $('mobilink-status').textContent='JSON indisponível: '+lastError}
  }
  function populate(){
    if(!dataset)return;
    const trains=dataset.trains.filter(x=>x.origin_direction.includes('Cais do Sodré → Cascais'));
    const select=$('mobilink-train'), prior=select.value;
    select.innerHTML=trains.map(t=>`<option value="${safe(t.train_id)}">${safe(clock(t.scheduled_arrival))} · ${safe(t.origin_direction)}</option>`).join('');
    select.value=trains.some(t=>t.train_id===prior)?prior:(trains.find(t=>clock(t.scheduled_arrival)==='08:45')||trains[0]).train_id;
    $('mobilink-delay').value=String((dataset.trains.find(t=>t.train_id===select.value)||{}).delay_minutes||0);
    render();
  }
  function shouldRender(){return !!dataset && $('station').value==='Oeiras' && currentView==='arrivals'}
  function render(){
    if(!shouldRender())return;
    const t=dataset.trains.filter(t=>t.scheduled_arrival>=dataset.simulation_clock).slice(0,8);
    $('station-name').textContent='Oeiras · CP (horário publicado)';
    $('board-title').textContent='CHEGADAS / ARRIVALS';
    $('dest-header').textContent='ORIGEM';
    $('clock').textContent=clock(dataset.simulation_clock);
    $('update-time').textContent='referência '+dataset.service_date;
    $('train-list').innerHTML=t.map(x=>{
       const delayed=x.delay_minutes>0;
       return `<tr><td class="time">${safe(clock(x.scheduled_arrival))}</td><td class="dest">${safe(x.origin_direction.startsWith('Cais')?'CAIS DO SODRÉ':'CASCAIS')}</td><td class="line">LC</td><td class="train">SUBU</td><td class="obs ${delayed?'delayed':''}">${delayed?'NOVA HORA: '+safe(clock(x.expected_arrival)):'HORÁRIO CP'}</td></tr>`
    }).join('');
    $('mobilink-status').textContent=lastDelivery || (dataset.buses.length?dataset.buses.length+' partidas GTFS importadas':'Só CP: falta GTFS Carris; autocarros TCP simulados');
  }
  window.MobiLinkBridge={shouldRender,render};
  $('mobilink-controls').hidden=false;
  $('station').value='Oeiras';
  setView('arrivals');
  const simulation=document.querySelector('.simulation');
  if(simulation)simulation.textContent='● HORÁRIO CP + ATRASOS SIMULADOS';
  $('mobilink-train').addEventListener('change',()=>{
    const t=dataset.trains.find(t=>t.train_id===$('mobilink-train').value);
    $('mobilink-delay').value=String(t?.delay_minutes||0);
  });
  $('mobilink-apply').addEventListener('click',async()=>{
    try{
      const resp=await fetch('/api/rail/delay',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({train_id:$('mobilink-train').value,delay_minutes:Number($('mobilink-delay').value)})});
      const j=await resp.json();if(!resp.ok||!j.ok)throw Error(j.error||'Erro a aplicar atraso');
      const d=j.delivery||{};
      lastDelivery = d.controller_processed
        ? ('Controller recebeu · RSUs '+(d.rsu_confirmed||[]).join(', ')+(d.hold_approved_by_simulated_operator?' · HOLD APROVADO':' · Sem HOLD aprovado'))
        : ('Estado: '+(d.status||'sem confirmação TCP'));
      await load();
    }catch(e){$('mobilink-status').textContent='Erro: '+e.message}
  });
  load();
  // Periodic refresh reflects changes from other clients. No random timing changes.
  setInterval(async()=>{await load()},5000);
})();
