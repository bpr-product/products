import {endpoint,el,metadata} from './components.js';

const AUTHORIZATION_ORIGINS = Object.freeze({github:'https://github.com',gmail:'https://accounts.google.com',calendar:'https://accounts.google.com'});
const TERMINAL = new Set(['connected','failed','cancelled','expired']);
let active = false;
const wait = ms => new Promise(resolve => setTimeout(resolve,ms));

export function validateAuthorization(result,provider) {
  const url = new URL(result.authorization_url);
  if (url.protocol !== 'https:' || url.origin !== AUTHORIZATION_ORIGINS[provider] || url.username || url.password || !/^[a-f0-9]{64}$/.test(result.attempt_id)) throw new Error('Invalid authorization destination.');
  return url.href;
}

function openWindow() {
  const width=520,height=680;
  const left=Math.max(0,Math.round(window.screenX+(window.outerWidth-width)/2));
  const top=Math.max(0,Math.round(window.screenY+(window.outerHeight-height)/2));
  // Open directly in the click event, before the first asynchronous request.
  const popup=window.open('about:blank','_blank',`popup=yes,width=${width},height=${height},left=${left},top=${top}`);
  if (!popup) throw new Error('Your browser blocked the connection window. Allow pop-ups for HUSH and try again.');
  try {
    popup.document.title='Connect | HUSH';
    const p=popup.document.createElement('p');p.textContent='Opening secure authorization…';p.style.cssText='font:16px system-ui;margin:3rem;text-align:center';popup.document.body.append(p);
    // No OAuth provider may navigate or script the original workspace. The
    // authenticated status endpoint is the only completion signal.
    popup.opener=null;
  } catch { /* Browser may isolate the popup. */ }
  return popup;
}

// One shared workflow for conversation cards and settings cards. No tokens,
// state values or pending questions are placed in browser storage.
export function bindAuthorization(control,error,{provider,call,onConnected,reconnect=false,capability=null}) {
  control.onclick=async()=>{
    if (control.disabled) return;
    error.hidden=true;
    if (active) {error.textContent='Finish or cancel the connection already in progress.';error.hidden=false;return;}
    let popup,attempt=null,stop=false,cancelling=false,completed=false,continued=false;
    const old=control.textContent;
    const progress=el('div','authorization-progress');progress.setAttribute('role','status');
    const note=el('span','authorization-note','Opening authorization window…');
    const cancel=el('button','ghost small authorization-cancel','Cancel');cancel.type='button';cancel.disabled=true;progress.append(note,cancel);
    const close=()=>{try{popup?.close();}catch{/* isolated browser window */}};
    const path=()=>endpoint(provider,`/authorization/${attempt}`);
    const loading=label=>{control.replaceChildren(el('span','button-spinner'),document.createTextNode(label));};
    try {
      popup=openWindow();active=true;
      control.disabled=true;control.setAttribute('aria-busy','true');loading('Connecting…');control.parentNode.append(progress);
      // A previously rendered card may be stale; if the user has already
      // connected elsewhere, resume without asking for another grant.
      const {integrations}=await call('GET','/p/integrations',undefined,12000);
      const item=integrations.find(i=>i.id===provider);
      if (!item?.available) throw new Error('This application has not been configured.');
      if (item.status==='connected'&&!reconnect&&(!capability||item.can_send===true)) {completed=true;close();loading('Connected');await onConnected();continued=true;return;}
      const start=await call('POST',endpoint(provider,'/connect'),capability?{capability}:undefined,15000);
      const destination=validateAuthorization(start,provider);attempt=start.attempt_id;
      if(popup.closed)throw new Error('The connection window was closed. Try again.');
      popup.location.replace(destination);
      loading('Waiting for approval…');note.textContent=`Complete authorization in the ${metadata(provider).name} window.`;cancel.disabled=false;
      cancel.onclick=async()=>{
        if(cancelling||stop)return;cancelling=true;cancel.disabled=true;note.textContent='Cancelling…';
        try {
          const result=await call('POST',path()+'/cancel',undefined,10000);
          if(result.status==='cancelled'||result.status==='expired'){stop=true;close();}
          else {note.textContent='Checking the authorization result…';}
        } catch(e){note.textContent=e.message||'Could not cancel. Try again.';}
        finally{cancelling=false;cancel.disabled=false;}
      };
      const deadline=Date.now()+10*60*1000;let failures=0;
      while(!stop&&Date.now()<deadline){
        await wait(1800);if(stop)break;
        let status;
        try {({status}=await call('GET',path(),undefined,10000));failures=0;}
        catch(e){if(e.status===401||++failures>=4)throw e;note.textContent='Reconnecting to HUSH…';continue;}
        if(status==='connected'){
          completed=true;close();loading('Connected');note.textContent='Connected. Continuing…';cancel.disabled=true;
          await onConnected();continued=true;return;
        }
        if(TERMINAL.has(status))throw new Error(status==='failed'?'Authorization was not completed. Try again.':status==='expired'?'The connection request expired. Try again.':'Connection cancelled. You can try again.');
        // A provider's COOP header can sever the window reference even while
        // consent is open. Do not mistake that for a cancelled OAuth request.
        if(!cancelling)note.textContent=status==='processing'?'Finishing your connection…':popup.closed?'Finish in the authorization window, or cancel and retry if you closed it.':`Complete authorization in the ${metadata(provider).name} window.`;
      }
      if(!stop){try{await call('POST',path()+'/cancel',undefined,10000);}catch{/* expired or already processing */}throw new Error('The connection request expired. Try again.');}
      note.textContent='Connection cancelled.';
    } catch(e) {
      error.textContent=completed?`Connected, but I could not continue automatically. ${e.message||'Try your question again.'}`:e.message||'Could not complete the connection. Try again.';
      error.hidden=false;
      if(attempt&&!completed&&!stop){try{await call('POST',path()+'/cancel',undefined,10000);}catch{/* original error is more useful */}}
    } finally {
      close();progress.remove();control.removeAttribute('aria-busy');control.disabled=completed&&continued;control.textContent=completed?(continued?'Connected':'Continue'):old;active=false;
      if(completed&&!continued){control.onclick=async()=>{if(control.disabled)return;control.disabled=true;error.hidden=true;try{await onConnected();control.textContent='Connected';}catch(e){error.textContent=e.message;error.hidden=false;control.disabled=false;}};}
      if(document.contains(control)&&!control.disabled)control.focus();
    }
  };
}
