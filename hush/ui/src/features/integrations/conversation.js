import {el,button,metadata,providerIcon,installLink,busy} from './components.js';
import {resourcePicker} from './resources.js';
import {bindAuthorization} from './authorization.js';

export function connectionCard(action,{active,call,resume,manage}) {
  const info=metadata(action.integration_id),card=el('section','connection-card');
  const head=el('div','connection-head');head.append(providerIcon(action.integration_id));const copy=el('div','connection-copy');copy.append(el('h4',null,info.name),el('span','muted',action.capability==='send'?'Permission to send approved emails':info.access));head.append(copy);card.append(head);
  if(!active){card.append(el('p','muted','Earlier connection request'));return card;}
  const error=el('p','err');error.hidden=true;error.setAttribute('role','alert');const actions=el('div','connection-actions'),picker=el('div','resource-picker');picker.hidden=true;
  const fresh=async()=>{const data=await call('GET','/p/integrations');const item=data.integrations.find(i=>i.id===action.integration_id);if(!item)throw new Error('This application is unavailable.');return item;};
  const continueButton=button('Continue',null,'ink');continueButton.onclick=busy(continueButton,error,()=>resume(),'Checking…');
  if(['connect','reconnect'].includes(action.kind)){
    card.append(el('p','connection-description',action.capability==='send'?'Gmail will ask you to allow sending. HUSH will show the exact email for your approval before sending anything.':info.privacy));
    const start=button(action.capability==='send'?'Allow Gmail sending':`${action.kind==='reconnect'?'Reconnect':'Connect'} ${info.name}`,null,'ink');
    bindAuthorization(start,error,{provider:action.integration_id,call,reconnect:action.kind==='reconnect',capability:action.capability||null,onConnected:()=>resume()});actions.append(start);
    if(action.integration_id==='github'){const install=button('Manage GitHub access',null);install.onclick=busy(install,error,async()=>{const item=await fresh();const link=installLink(item);if(!link)throw new Error('GitHub access settings are unavailable.');install.replaceWith(link);link.focus();},'Loading…');actions.append(install);}
  } else if(action.kind==='choose_resource'){
    card.append(el('p','connection-description','Choose the repository for this question. I’ll remember this choice in the conversation.'));
    const choices=el('div','connection-choices');for(const name of action.options||[]){const b=button(name,null,'resource-option');b.append(el('span','muted','→'));b.onclick=busy(b,error,()=>resume(name),'Checking…');choices.append(b);}card.append(choices);
    const more=button('Choose another repository',null,'ghost');more.onclick=busy(more,error,async()=>{const item=await fresh();picker.hidden=false;resourcePicker(picker,item,{call,onSelect:resume,onClose:()=>picker.hidden=true});},'Loading…');actions.append(more);
  } else if(action.kind==='select_resource'){
    card.append(el('p','connection-description','Choose which repository HUSH can read. Your original question will continue automatically.'));
    const choose=button('Choose repository',null,'ink');choose.onclick=busy(choose,error,async()=>{const item=await fresh();if(item.status!=='connected')return resume();picker.hidden=false;resourcePicker(picker,item,{call,onSelect:resume,onClose:()=>picker.hidden=true});},'Loading…');actions.append(choose);
  } else if(action.kind==='unavailable'){
    card.append(el('p','connection-description','This application is not configured for your workspace yet.'));
    actions.append(button('View integrations',manage,'ghost bordered'),continueButton);
  } else {
    card.append(el('p','connection-description','I couldn’t complete the live check. You can retry or review the connection.'));
    actions.append(continueButton,button('Manage connection',manage,'ghost'));
  }
  card.append(actions,picker,error);return card;
}

export function privateResultCard(result){
  const mail=result.kind==='messages',compact=mail&&['summary','count'].includes(result.response);
  const card=el('section',`live-result-card${compact?' compact-result':''}`),head=el('div','connection-head');head.append(providerIcon(result.provider));
  const copy=el('div','connection-copy');
  const range=result.start_date?(result.start_date===result.end_date?result.start_date:`${result.start_date} – ${result.end_date}`):null;
  const mailbox=({inbox:'Inbox',sent:'Sent',all:'All mail'})[result.query?.mailbox]||'Inbox';
  const scope=mail?`${mailbox}${result.response==='summary'?` · ${result.summary_basis==='sampled subjects'?'subject-based highlights':'preview-based digest'}`:''}${range?` · ${range}`:''}`:`${range} · ${result.timezone}`;
  copy.append(el('h4',null,compact?'Gmail':result.title),el('span','muted',scope));head.append(copy);card.append(head);
  if(!compact){
    if(mail&&Number.isInteger(result.count))card.append(el('div','live-result-count',`${result.count} ${result.query?.unread||result.title.startsWith('Unread')?'unread ':''}messages${range?' in this period':''}`));
    const records=el('div','live-result-records');
    for(const record of result.records||[]){
      const row=el('div','live-result-row');row.append(el('div','live-result-title',record.title));
      if(mail){
        let date=record.date||'';
        if(result.timezone&&/^\d{4}-\d{2}-\d{2}T/.test(date)){
          const parsed=new Date(date);if(!Number.isNaN(parsed.valueOf()))date=parsed.toLocaleString(undefined,{timeZone:result.timezone,dateStyle:'medium',timeStyle:'short'});
        }
        row.append(el('div','muted',record.recipient?`To: ${record.recipient}`:record.sender||'Unknown sender'),el('div','live-result-time',date));
      }else {
        const format=v=>{if(!v||record.all_day)return v;const d=new Date(v);return Number.isNaN(d.valueOf())?v:d.toLocaleString(undefined,{timeZone:result.timezone,dateStyle:'medium',timeStyle:'short'});};
        row.append(el('div','live-result-time',record.all_day?`${record.start} · All day`:`${format(record.start)} – ${format(record.end)}`));
      }
      records.append(row);
    }
    if(!(result.records||[]).length)records.append(el('p','muted',mail?'No matching messages returned.':'No events in this date range.'));
    card.append(records);
  }
  if(result.limited)card.append(el('p','muted',result.next_page_token?'Ask for the next page to continue this search.':result.response==='summary'?'Highlights from a limited sample. Open Gmail for the complete mailbox.':'Showing a limited set of results. Open the connected application for the complete list.'));
  const footer=el('div','live-result-footer');const link=el('a','ghost small',result.provider==='gmail'?'Open Gmail ↗':'Open Calendar ↗');link.href=result.provider==='gmail'?'https://mail.google.com/':'https://calendar.google.com/';link.target='_blank';link.rel='noopener noreferrer';const checked=new Date(result.observed_at);footer.append(el('span','muted',Number.isNaN(checked.valueOf())?'Read only':`Read only · checked ${checked.toLocaleString()}`),link);card.append(footer);return card;
}
