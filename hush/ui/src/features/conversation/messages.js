// Small, safe text renderer for the existing conversation DOM. No injected HTML,
// remote images, arbitrary links or executable content from a model response.
function element(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n;}
function inline(node,text){
  const re=/(\*\*([^*\n]+)\*\*|`([^`\n]+)`)/g;let cursor=0;
  for(const match of text.matchAll(re)){node.append(document.createTextNode(text.slice(cursor,match.index)));node.append(element(match[2]?'strong':'code',null,match[2]||match[3]));cursor=match.index+match[0].length;}
  node.append(document.createTextNode(text.slice(cursor)));
}
export function assistantBubble(content){
  const bubble=element('div','bubble assistant-copy');
  const lines=String(content??'').replace(/\r\n/g,'\n').split('\n');let paragraph=[],list=null,code=null;
  const flush=()=>{if(paragraph.length){const p=element('p');inline(p,paragraph.join('\n'));bubble.append(p);paragraph=[];}list=null;};
  for(const line of lines){
    if(line.startsWith('```')){if(code){bubble.append(code);code=null;}else{flush();code=element('pre','assistant-code','');}continue;}
    if(code){code.textContent+=line+'\n';continue;}
    if(!line.trim()){flush();continue;}
    const heading=line.match(/^#{1,4}\s+(.+)$/),item=line.match(/^\s*(?:([-*])\s+|(\d+)\.\s+)(.+)$/);
    if(heading){flush();const h=element('div','assistant-heading');inline(h,heading[1]);bubble.append(h);continue;}
    if(item){if(paragraph.length)flush();const kind=item[2]?'ol':'ul';if(!list||list.tagName.toLowerCase()!==kind){list=element(kind);if(item[2])list.start=Number(item[2]);bubble.append(list);}const li=element('li');inline(li,item[3]);list.append(li);continue;}
    if(list)list=null;paragraph.push(line);
  }
  if(code)bubble.append(code);flush();return bubble;
}

export function memoryReceipt(payload){
  const saved=payload.saved||[],updated=payload.updated||[],history=payload.history||[],known=payload.already_known||[],conflicts=payload.conflicts||[],stale=payload.stale||[];
  const failure=payload.extraction==='failed';
  const count=saved.length+updated.length+history.length+known.length;
  if(!count&&!failure&&!payload.source_kept&&!conflicts.length&&!stale.length)return null;
  const details=element('details','memory-receipt');
  let label=failure?'Memory not updated':updated.length?'Memory updated':saved.length?'Saved to memory':history.length?'Added to memory history':known.length?'Memory confirmed':'Message saved';
  if(conflicts.length)label='Memory needs review';
  const summary=element('summary');summary.append(element('span','receipt-mark',failure||conflicts.length?'!':'✓'),element('span',null,label),element('span','receipt-chevron','⌄'));details.append(summary);
  const body=element('div','memory-receipt-body');
  if(failure)body.append(element('p',null,payload.source_kept?'Your message is still searchable, but the structured memory update did not finish. You can try again.':'I couldn’t save this update. Try again.'));
  const groups=[['Saved',saved],['Updated',updated.map(u=>`${u.was} → ${u.now}`)],['Earlier experience / history',history],['Already remembered',known],['Needs review',conflicts],['No longer current',stale]];
  for(const [title,items] of groups){if(!items.length)continue;const section=element('div','receipt-group');section.append(element('div','receipt-label',title));for(const item of items)section.append(element('div','receipt-item',item));body.append(section);}
  if(!count&&!failure&&payload.source_kept)body.append(element('p',null,'Your message is searchable, but no new structured memory was created.'));
  details.append(body);return details;
}

export function evidenceButton(payload,onOpen){
  const count=(payload.cited?.length||payload.evidence?.length||0)+(payload.external_sources?.length||0);
  if(!count)return null;
  const button=element('button','evidence-link',`${count} ${count===1?'source':'sources'}`);button.type='button';button.setAttribute('aria-label',`View ${count} supporting ${count===1?'source':'sources'}`);button.onclick=onOpen;return button;
}
