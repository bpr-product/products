// Fixed provider icons and shared controls. Provider/user strings are always text.
export const providers = {
  github: { name: 'GitHub', category: 'Development', description: 'Issues, pull requests and repository progress', access: 'Read-only · authorised repositories', privacy: 'HUSH reads repositories approved in GitHub and selected here. If only one is available, a direct question can use it without saving a selection. Relevant records may be sent to the configured AI provider and saved in the conversation.' },
  gmail: { name: 'Gmail', category: 'Communication', description: 'Mail searches, email digests and approved sending', access: 'Mail reading · optional sending', privacy: 'HUSH searches authorized mail folders and reads headers or short previews for a local digest. It does not read full message bodies or send retrieved Gmail data to the AI provider. Results stay in HUSH conversation history. Sending requires separate permission and your confirmation for each email.' },
  calendar: { name: 'Google Calendar', category: 'Schedule', description: 'Meetings, upcoming events and daily agendas', access: 'Read-only · primary calendar', privacy: 'HUSH reads event titles and times. Results stay in HUSH conversation history and are not sent to the AI provider.' },
};
export const metadata = (id) => providers[id] || {name:'Connected application',category:'Application',description:'',access:'Read-only',privacy:''};
export function el(tag,cls,text) { const node=document.createElement(tag); if(cls)node.className=cls;if(text!=null)node.textContent=text;return node; }
export function button(text,action,cls='ghost') { const node=el('button',cls,text);node.type='button';node.onclick=action;return node; }
export const endpoint=(id,suffix='')=>`/p/integrations/${encodeURIComponent(id)}${suffix}`;
export function providerIcon(id) {
  const wrap=el('div',`provider-icon provider-${id}`);wrap.setAttribute('aria-hidden','true');
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('width','26');svg.setAttribute('height','26');
  const paths={github:[['currentColor','M12 .9a11.1 11.1 0 0 0-3.5 21.65c.56.1.76-.24.76-.54v-2.08c-3.1.67-3.75-1.32-3.75-1.32-.5-1.28-1.23-1.62-1.23-1.62-1-.69.07-.68.07-.68 1.1.08 1.69 1.13 1.69 1.13.98 1.69 2.58 1.2 3.2.92.1-.72.38-1.2.7-1.48-2.48-.28-5.08-1.24-5.08-5.5 0-1.21.43-2.2 1.13-2.98-.11-.28-.49-1.41.11-2.94 0 0 .92-.3 3.04 1.14a10.6 10.6 0 0 1 5.54 0c2.11-1.44 3.04-1.14 3.04-1.14.6 1.53.22 2.66.11 2.94.71.77 1.13 1.77 1.13 2.98 0 4.27-2.6 5.2-5.08 5.48.4.35.76 1.04.76 2.1v3.05c0 .3.2.64.77.54A11.1 11.1 0 0 0 12 .9Z']],gmail:[['#4285F4','M2 6v13h4V9L2 6Z'],['#34A853','M18 9v10h4V6l-4 3Z'],['#EA4335','M2 4.5V9l10 7.1L22 9V4.5l-10 7-10-7Z'],['#FBBC04','M18 7.3 22 4.5V9l-4 2.8V7.3Z'],['#C5221F','M2 4.5 6 7.3v4.5L2 9Z']],calendar:[['#4285F4','M3 4h18v16H3z'],['#fff','M5 7h14v11H5z'],['#34A853','M19 7h2v13H8v-2h11z'],['#FBBC04','M3 17h5v3H3z'],['#EA4335','M3 4h18v3H3z'],['#4285F4','M9 10h5v1.4h-3v1.3h2.2c.8 0 1.3.5 1.3 1.5 0 1.3-.7 2-2 2H9v-1.3h3c.5 0 .7-.2.7-.6 0-.3-.2-.5-.7-.5H9z']]};
  for(const [fill,d] of paths[id]||[['currentColor','M4 4h16v16H4z']]){const path=document.createElementNS(svg.namespaceURI,'path');path.setAttribute('d',d);path.setAttribute('fill',fill);svg.append(path);}wrap.append(svg);return wrap;
}
export function installLink(item) {
  if(item.id!=='github'||!item.install_url)return null;
  let url;try{url=new URL(item.install_url);}catch{return null;}
  if(url.origin!=='https://github.com'||!/^\/apps\/[a-zA-Z0-9-]+\/installations\/new$/.test(url.pathname))return null;
  const link=el('a','ghost integration-link','Manage GitHub access ↗');link.href=url.href;link.target='_blank';link.rel='noopener noreferrer';return link;
}
export function busy(control,error,fn,label='Working…') {
  return async()=>{if(control.disabled)return;const old=control.textContent;control.disabled=true;control.textContent=label;control.setAttribute('aria-busy','true');error.hidden=true;
    try{await fn();}catch(e){error.textContent=e.message||'Something went wrong. Try again.';error.hidden=false;}finally{control.disabled=false;control.textContent=old;control.removeAttribute('aria-busy');}};
}
