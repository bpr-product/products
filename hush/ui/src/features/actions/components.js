import {el,button,providerIcon} from '../integrations/components.js';

// Every external write has an immutable, server-owned preview and a deliberate
// approval control. The browser sends only the decision, never email contents.
export function actionCard(proposal,{active,decide}) {
  if(proposal.type!=='send_email')return null;
  const card=el('section','connection-card action-card');
  const head=el('div','connection-head');head.append(providerIcon('gmail'));
  const copy=el('div','connection-copy');
  const states={pending:'Review before sending',executing:'Delivery not confirmed',sent:'Sent through Gmail',cancelled:'Cancelled',expired:'Draft expired',failed:'Not sent',unknown:'Delivery not confirmed'};
  const status=states[proposal.status]||'Action unavailable';
  copy.append(el('h4',null,proposal.status==='sent'?'Email sent':'Email'),el('span','muted',status));head.append(copy);card.append(head);
  const details=el('dl','action-fields');
  for(const [label,value] of [['From',proposal.sender],['To',proposal.draft?.to],['Subject',proposal.draft?.subject]]){
    details.append(el('dt',null,label),el('dd',null,value||'—'));
  }
  card.append(details,el('div','action-body',proposal.draft?.body||''));
  const error=el('p','err');error.hidden=true;error.setAttribute('role','alert');
  const actions=el('div','connection-actions');
  if(proposal.status==='pending'){
    if(!active){card.append(el('p','muted','Earlier draft. Ask again to prepare a new email.'));return card;}
    if(Date.parse(proposal.expires_at)<=Date.now()){card.append(el('p','muted','This draft has expired. Ask again to prepare it.'));return card;}
    card.append(el('p','connection-description','Nothing will be sent until you confirm.'));
    const send=button('Send email',null,'ink'),cancel=button('Cancel',null,'ghost bordered');
    const submit=async choice=>{
      if(send.disabled||cancel.disabled)return;
      send.disabled=true;cancel.disabled=true;error.hidden=true;card.setAttribute('aria-busy','true');
      const clicked=choice==='approve'?send:cancel;const original=clicked.textContent;
      clicked.replaceChildren(el('span','button-spinner'),document.createTextNode(choice==='approve'?'Sending…':'Cancelling…'));
      try{await decide(choice);}catch(e){error.textContent=choice==='approve'?'Could not confirm the result. Refresh this conversation and check Gmail Sent before attempting another email.':(e.message||'Could not cancel. Refresh and try again.');error.hidden=false;}
      finally{clicked.textContent=original;card.removeAttribute('aria-busy');
        // An uncertain send is not a retry button. Refresh the durable receipt.
        if(choice==='cancel'){send.disabled=false;cancel.disabled=false;}}
    };
    send.onclick=()=>submit('approve');cancel.onclick=()=>submit('cancel');actions.append(send,cancel);
  }else if(['unknown','executing','sent'].includes(proposal.status)){
    if(proposal.status!=='sent')card.append(el('p','muted','Check Gmail Sent before preparing another email. HUSH will not automatically retry a send.'));
    const link=el('a','ghost small','Open Gmail ↗');link.href='https://mail.google.com/';link.target='_blank';link.rel='noopener noreferrer';actions.append(link);
  }
  card.append(actions,error);return card;
}
