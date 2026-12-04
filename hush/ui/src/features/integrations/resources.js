import {el,button,endpoint,installLink,busy} from './components.js';
// Same resource picker in settings and in a conversation. Search is scoped to
// the current page, and every Add is verified by the server against its inventory.
export function resourcePicker(root,item,{call,onSelect,onClose}) {
  root.replaceChildren();root.className='resource-picker';
  const header=el('div','picker-heading');header.append(el('h4',null,'Choose a repository'));
  const close=button('Close',onClose);header.append(close);root.append(header);
  const list=el('div','picker-list'),error=el('p','err');error.hidden=true;error.setAttribute('role','alert');root.append(list,error);
  let version=0;
  const work=async fn=>{error.hidden=true;try{await fn();}catch(e){error.textContent=e.message;error.hidden=false;list.replaceChildren();const retry=button('Try again',()=>work(fn));list.append(retry);}};
  const paging=(data,page,fn)=>{const p=el('div','picker-paging');if(page>1)p.append(button('Previous',()=>work(()=>fn(page-1))));p.append(el('span','muted',`Page ${page}`));if(data.has_more)p.append(button('Next',()=>work(()=>fn(page+1))));return p;};
  async function containers(page){const v=++version;list.replaceChildren(el('p','muted dots','Finding accounts'));const data=await call('GET',endpoint(item.id,`/containers?page=${page}`));if(v!==version)return;list.replaceChildren();
    if(!data.items.length){list.append(el('p','muted','No GitHub App installations are available. Install the app and allow the repositories you want to use.'));const link=installLink(item);if(link)list.append(link);list.append(button('Check again',()=>work(()=>containers(1))));return;}
    if(data.items.length===1&&!data.has_more&&page===1)return repositories(data.items[0],1);
    for(const c of data.items){const b=button(c.name,()=>work(()=>repositories(c,1)),'resource-option');b.append(el('span','muted','→'));list.append(b);}list.append(paging(data,page,containers));}
  async function repositories(container,page){const v=++version;list.replaceChildren(el('p','muted dots','Finding repositories'));const data=await call('GET',endpoint(item.id,`/resources/available?container_id=${encodeURIComponent(container.id)}&page=${page}`));if(v!==version)return;
    list.replaceChildren();list.append(button('← Accounts',()=>work(()=>containers(1))));
    const search=el('input','picker-search');search.type='search';search.placeholder='Filter this page';search.setAttribute('aria-label','Filter repositories on this page');list.append(search);
    const results=el('div','picker-results');list.append(results);const draw=()=>{results.replaceChildren();const filter=search.value.toLowerCase().trim();const repos=data.items.filter(r=>r.name.toLowerCase().includes(filter));if(!repos.length)results.append(el('p','muted','No matching repositories on this page.'));
      for(const repo of repos){const row=el('div','integration-resource');row.append(el('span','resource-name',repo.name));const selected=item.resources.some(r=>r.external_id===repo.external_id);
        const choose=button(selected?'Use':'Select',null,'ink small');choose.onclick=busy(choose,error,async()=>{if(!selected)await call('POST',endpoint(item.id,'/resources'),{container_id:container.id,external_id:repo.external_id,page});await onSelect(repo.name);},'Selecting…');row.append(choose);results.append(row);}};search.oninput=draw;draw();list.append(paging(data,page,p=>repositories(container,p)));}
  void work(()=>containers(1));
}
