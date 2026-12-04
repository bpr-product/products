import {el,button,endpoint,metadata,providerIcon,installLink,busy} from './features/integrations/components.js';
import {resourcePicker} from './features/integrations/resources.js';
import {bindAuthorization} from './features/integrations/authorization.js';

export function renderIntegrations(root,items,{call,reload,confirm,investigate}) {
  root.replaceChildren();
  const summary=el('div','integration-summary');summary.append(el('span','connection-dot'),el('span',null,`${items.filter(i=>i.status==='connected').length} connected`),el('span','muted',`· ${items.length} available applications`));root.append(summary);
  const grid=el('div','integration-grid');root.append(grid);
  for (const item of items) {
    const info=metadata(item.id),card=el('section','integration-card');
    const header=el('div','integration-head');header.append(providerIcon(item.id));
    const status=el('span','connection-status '+(item.status==='connected'?'is-connected':''),!item.available?'Not configured':item.status==='connected'?'Connected':item.status==='reconnect_required'?'Reconnect':'Not connected');header.append(status);card.append(header);
    const details=el('div','integration-copy');details.append(el('span','integration-kicker',info.category),el('h3',null,item.name),el('p','muted',item.description));card.append(details,el('div','integration-access',item.id==='gmail'&&item.status==='connected'?(item.can_send?'Read mail · send with approval':'Read-only · mail'):info.access));
    const error=el('p','err');error.hidden=true;error.setAttribute('role','alert');const actions=el('div','integration-actions');
    if(item.status==='connected'){
      const account=el('div','integration-account');account.append(el('span','muted','Connected as'),el('div','connected-name',item.account_name));card.append(account);
      if(item.requires_selection!==false){const resources=el('div','integration-resources');resources.append(el('h4',null,`${item.resources.length} selected ${item.resource_label}`));
        if(!item.resources.length)resources.append(el('p','muted','Ask about the only authorised repository, or select repositories to narrow access.'));
        const preview=el('div','selected-resources');for(const r of item.resources){const line=el('div','integration-resource');line.append(el('span','resource-name',r.name));const remove=button('Remove',null,'ghost small');remove.setAttribute('aria-label',`Remove ${r.name}`);remove.onclick=busy(remove,error,async()=>{await call('POST',endpoint(item.id,`/resources/${encodeURIComponent(r.external_id)}/remove`));await reload();});line.append(remove);preview.append(line);}resources.append(preview);card.append(resources);
        const picker=el('section','resource-picker');picker.hidden=true;const manage=button('Manage repositories',()=>{picker.hidden=!picker.hidden;if(!picker.hidden)resourcePicker(picker,item,{call,onSelect:async()=>{await reload();},onClose:()=>{picker.hidden=true;}});},'ghost bordered');actions.append(manage);card.append(picker);
      }
      const question=item.id==='gmail'?'What unread messages do I have?':item.id==='calendar'?'What meetings do I have today?':'Are there any open issues or pull requests in my repository?';
      actions.append(button('Ask HUSH',()=>investigate(question),'ink'));
    } else if(item.available){
      const connect=button(item.status==='reconnect_required'?'Reconnect':'Connect',null,'ink');
      bindAuthorization(connect,error,{provider:item.id,call,reconnect:item.status==='reconnect_required',onConnected:reload});actions.append(connect);
    } else {card.append(el('p','muted integration-unavailable','Available once your workspace administrator configures this application.'));}
    const link=installLink(item);if(link)actions.append(link);
    if(item.status!=='not_connected'){
      const disconnect=button('Disconnect',null,'ghost');disconnect.onclick=busy(disconnect,error,async()=>{if(!await confirm({text:`Disconnect ${item.name}? HUSH will stop accessing this account. Previous conversation answers remain until you delete their chat.`,ok:'Disconnect',danger:true}))return;
        const result=await call('POST',endpoint(item.id,'/disconnect'));if(!result.provider_revoked)await confirm({text:`Local access was removed. Remote revocation could not be confirmed; you can revoke HUSH from your ${item.name} account settings.`,ok:'OK'});await reload();});actions.append(disconnect);
    }
    const privacy=el('details','integration-privacy');privacy.append(el('summary',null,'How your data is used'),el('p','muted',info.privacy));card.append(actions,error,privacy);grid.append(card);
  }
}
