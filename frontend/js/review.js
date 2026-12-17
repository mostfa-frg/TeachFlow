function mountReview(root, route, escapeHtml, reportFailure, changed) {
  const status = document.createElement('p');
  status.setAttribute('role','status');
  const body = document.createElement('div');
  root.replaceChildren(status,body);
  let review, bundle, lastAction;
  async function perform(label, action) {
    lastAction = action;
    showBookWait(status, 'Working…');
    body.inert = true;
    try {
      await action();
      status.textContent = '';
      return true;
    } catch (error) {
      status.textContent = reportFailure(label,error) + ' ';
      const retry = document.createElement('button');
      retry.className = 'btn';
      retry.textContent = 'Retry';
      retry.onclick = () => perform(label,lastAction);
      status.append(retry);
    } finally { body.inert = false; }
  }
  const createdTime = record => Date.parse(record.created_at && /(?:Z|[+-]\d\d:\d\d)$/.test(record.created_at)
    ? record.created_at : record.created_at + 'Z');
  const modeLabel = mode => mode==='manual' ? 'Manual review draft' : 'AI-generated proposal';
  async function list() {
    const rows = await reviewApi.list(route.group,route.session);
    body.innerHTML = `<header class="transcript-heading"><div class="eyebrow">Session debrief</div><h1>${escapeHtml(route.title||"What did you cover?")}</h1></header>
      <div class="transcript-imports" style="grid-template-columns:1fr">
        <section class="transcript-card"><h2>What did you cover?</h2>
          <p>Paste notes or choose a TXT, MD, VTT or SRT file up to 100 KB. TeachFlow checks each objective and highlights gaps. Your configured AI provider receives the submitted text.</p>
          <textarea id="session-notes" aria-label="Session notes" rows="5" placeholder="Paste your transcript or teaching notes here…"></textarea><label class="btn transcript-picker">Choose file<input id="transcript-file" type="file" accept=".txt,.md,.vtt,.srt"></label>
          <div class="transcript-selection" hidden><span data-filename></span> <button type="button" class="btn primary" id="upload-transcript">Analyze session</button></div>
        </section>
      </div>
      <section class="transcript-reviews"><header><h2>Previous debriefs</h2><button type="button" class="btn" data-refresh>Refresh reviews</button></header>
      <div data-review-list></div></section>`;
    const reviews = body.querySelector('[data-review-list]');
    function showRows(rows) {
      reviews.innerHTML = rows.map(r=>`<button class="btn transcript-record" data-review="${escapeHtml(r.id)}"><strong>${escapeHtml(r.filename)}</strong><span>${escapeHtml(r.state)}</span></button>`).join('') || '<p>Your imported transcripts will appear here.</p>';
    }
    showRows(rows);
    const picker = body.querySelector('#transcript-file');
    const upload = body.querySelector('#upload-transcript');
    const notes=body.querySelector('#session-notes');
    const selected=()=>picker.files[0] || (notes.value.trim() ? new File([notes.value],'Session notes.txt',{type:'text/plain'}) : null);
    picker.onchange=notes.oninput=()=>{
      const file=selected();
      notes.disabled=!!picker.files[0];
      picker.disabled=!!notes.value.trim();
      body.querySelector('.transcript-selection').hidden=!file;
      body.querySelector('[data-filename]').textContent=file ? file.name+' · '+Math.ceil(file.size/1000)+' KB' : '';
      upload.disabled=!!file && file.size>100000;
      if(upload.disabled)body.querySelector('[data-filename]').textContent+=' · Shorten to 100 KB';
    };
    const clear=document.createElement('button');
    clear.className='btn';
    clear.textContent='Clear';
    clear.onclick=()=>{picker.value=notes.value='';picker.onchange();};
    upload.after(clear);
    upload.onclick = () => {
      const file = selected();
      if (file) perform('Could not review the transcript', async()=>{
        showReview(await reviewApi.upload(route.group, route.session, file));
        await changed();
      });
    };
    body.querySelector('[data-refresh]').onclick = () => perform('Could not refresh reviews', async()=>{
      showRows(await reviewApi.list(route.group,route.session));
    });
    reviews.onclick = event => {
      const row = event.target.closest('[data-review]');
      if (row) perform('Could not open the transcript review', async()=>showReview(await reviewApi.read(row.dataset.review)));
    };

  }

  function evidencePosition(quote, cues = []) {
    const match = cues.find(cue => cue.start <= quote.start && quote.start < cue.end);
    return match ? match.start_time + ' · ' : '';
  }

  function recordActions(record, kind, show) {
    const area = document.createElement('div');
    body.append(area);
    const path = '/'+kind+'s/'+record.id;
    for (const action of ['Reopen','Delete']) {
      if (action==='Reopen' && record.state!=='approved') continue;
      const button = document.createElement('button');
      button.className = 'btn';
      button.textContent = action+' '+kind;
      area.append(button);
      button.onclick = () => perform(button.textContent,async()=>{
        const detail = kind==='review' ? ' and its follow-up package' : '';
        if (!window.confirm(action+' this '+kind+detail+'?')) return;
        if (action==='Reopen') show(await apiRequest(path+'/reopen',{method:'POST'}));
        else {
          await apiRequest(path,{method:'DELETE'});
          body.replaceChildren();
          status.textContent='';
          if (kind==='package') showReview(await reviewApi.read(record.review_id));
          else if (route.group && route.session) await list();
          else body.textContent='Review deleted.';
        }
        await changed();
      });
    }
  }

  function showReview(record) {
    review = record;
    body.dataset.record='review/'+record.id;
    const locked = review.state==='approved';
    const points = Array.from(review.transcript);
    const ordered = [...review.findings].sort((a,b)=>Number(a.status==='covered')-Number(b.status==='covered'));
    body.innerHTML = `<div class="debrief">
      <div class="eyebrow">Session debrief · ${escapeHtml(review.state)}</div>
      <h1>${escapeHtml(review.title)}</h1>
      <p class="muted">${modeLabel(review.mode)} · ${escapeHtml(review.filename)}</p>
      ${review.notice ? `<p role="status">${escapeHtml(review.notice)}</p>` : ''}
      <div class="coverage-summary" aria-live="polite"></div>
      <p>Check gaps first. This review won’t change group progress.</p>
      ${ordered.map(f=>`<fieldset data-index="${f.objective_index}">
        <legend>${escapeHtml(review.objectives[f.objective_index])}</legend>
        <label>Coverage <select name="status" ${locked?'disabled':''}>${['covered','partial','not observed','unclear'].map(k=>`<option ${f.status===k?'selected':''}>${k}</option>`).join('')}</select></label>
        <div data-quotes></div>
        <textarea hidden name="evidence" ${locked?'readonly':''}>${escapeHtml(JSON.stringify(f.evidence))}</textarea>
        ${locked?'':'<div data-matches></div>'}
        <label>Reason or next step<textarea name="reason" maxlength="600" rows="2" ${locked?'readonly':''} placeholder="What should you revisit next time?">${escapeHtml(f.reason || '')}</textarea></label>
        ${locked?'':'<button class="btn" data-find>Select a passage</button>'}
      </fieldset>`).join('')}
      ${locked?'<section class="transcript-card" data-next><h2>Next session</h2><ul></ul><button class="btn" data-copy-plan>Copy teaching plan</button></section>':''}
      <details data-source><summary>Full transcript</summary>
        <p data-help></p><pre tabindex="0" dir="auto"></pre>
        ${locked?'':'<button class="btn" data-attach hidden>Use selected text</button>'}
      </details>
      <div class="review-actions">${locked?'<button class="btn primary" id="package">Open follow-up package</button>':'<button class="btn" id="save-findings">Save draft</button> <button class="btn primary" id="approve-review">Approve debrief</button> <button class="btn" id="approve-follow">Approve and draft follow-up</button>'}</div>
      </div>`;
    if(root.isConnected) restoreFields(body,mountedPage);
    recordActions(record,"review",showReview);
    const fields = [...body.querySelectorAll("fieldset")];
    const source = body.querySelector('[data-source]');
    const transcript = source.querySelector('pre');
    transcript.textContent = review.transcript;
    const quotes = field=>JSON.parse(field.querySelector('[name=evidence]').value);
    const suggestions = {};
    function summary(){
      const count = key=>fields.filter(field=>field.querySelector('select').value===key).length;
      body.querySelector('.coverage-summary').textContent =
        `${count('covered')} covered  ·  ${count('partial')} partial  ·  ${count('not observed')} not observed  ·  ${count('unclear')} unclear`;
    }
    function renderQuotes(field){
      const attached = quotes(field);
      const matches = (suggestions[field.dataset.index]||[]).filter(m=>!attached.some(q=>q.start===m.start&&q.end===m.end));
      function card(q,i,proposed){
        const context = points.slice(Math.max(0,q.start-100),q.start).join('');
        const after = points.slice(q.end,q.end+100).join('');
        return `<blockquote><span dir="auto">${escapeHtml(evidencePosition(q,review.cues))}${escapeHtml(q.snippet)}</span>
          <details><summary>Read in context</summary><div dir="auto">${escapeHtml(context)}<mark>${escapeHtml(q.snippet)}</mark>${escapeHtml(after)}</div></details>
          ${locked?'':`<button class="btn" ${proposed?'data-use':'data-remove'}="${i}">${proposed?'Use quote':'Remove quote'}</button>`}</blockquote>`;
      }
      field.querySelector('[data-quotes]').innerHTML = attached.map((q,i)=>card(q,i,false)).join('')||'<p class="muted">No evidence attached.</p>';
      if(locked)return;
      field.querySelector('[data-matches]').innerHTML = matches.length?'<strong>Possible matches · check before using</strong>'+matches.map((q,i)=>card(q,i,true)).join(''):'';
      field.querySelectorAll('[data-use]').forEach(b=>b.onclick=()=>attach(field,matches[b.dataset.use]));
      field.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{
        attached.splice(Number(b.dataset.remove),1);
        field.querySelector('[name=evidence]').value=JSON.stringify(attached);
        renderQuotes(field);
      });
    }
    function attach(field,q){
      const items = quotes(field);
      if(items.length>=10){status.textContent='Up to ten quotes per objective.';return;}
      if(!items.some(x=>x.start===q.start&&x.end===q.end))items.push(q);
      field.querySelector('[name=evidence]').value=JSON.stringify(items);
      renderQuotes(field);
    }
    summary();
    if(locked){
      const plan=body.querySelector('[data-next]');
      const steps=ordered.filter(f=>f.status!=='covered').map(f=>{
        const action={'partial':'Revisit','not observed':'Check coverage','unclear':'Verify'}[f.status];
        const step=action+' · '+review.objectives[f.objective_index]+(f.reason?' — '+f.reason:'');
        const item=document.createElement('li');
        item.textContent=step;
        plan.querySelector('ul').append(item);
        return step;
      });
      plan.hidden=!steps.length;
      const copy=plan.querySelector('button');
      copy.onclick=()=>perform('Could not copy the plan',async()=>{
        await navigator.clipboard.writeText(steps.join('\n'));
        copy.textContent='Copied';
      });
    }
    let target;
    for(const field of fields){
      renderQuotes(field);
      if(locked)continue;
      field.querySelector('select').onchange=summary;
      field.querySelector('[data-find]').onclick=()=>{
        target=field;
        source.open=true;
        source.querySelector('[data-help]').textContent='Highlight evidence for “'+field.querySelector('legend').textContent+'”';
        source.querySelector('[data-attach]').hidden=false;
        window.getSelection().removeAllRanges();
        source.scrollIntoView({block:'center'});
      };
    }
    if(!locked){
      if(fields.some(f=>!quotes(f).length)){
        const waiting=fields.filter(f=>!quotes(f).length);
        waiting.forEach(f=>f.querySelector('[data-matches]').textContent='Finding possible evidence…');
        apiRequest('/reviews/'+record.id+'/suggestions').then(data=>{
          if(review!==record)return;
          Object.assign(suggestions,data);
          waiting.forEach(renderQuotes);
        }).catch(()=>waiting.forEach(f=>f.querySelector('[data-matches]').textContent='Search unavailable. Select a passage below.'));
      }
      source.querySelector('[data-attach]').onclick=()=>{
        const selection=window.getSelection();
        if(!selection.rangeCount || selection.isCollapsed || !transcript.contains(selection.getRangeAt(0).commonAncestorContainer)){
          source.querySelector('[data-help]').textContent='Highlight a passage in the transcript first.';return;
        }
        const range=selection.getRangeAt(0);
        const prefix=range.cloneRange();
        prefix.selectNodeContents(transcript);
        prefix.setEnd(range.startContainer,range.startOffset);
        const start=Array.from(prefix.toString()).length;
        const end=start+Array.from(range.toString()).length;
        if(end-start>2000 || !range.toString().trim()){
          source.querySelector('[data-help]').textContent='Select 1–2,000 characters of evidence.';return;
        }
        attach(target,{start,end,snippet:points.slice(start,end).join('')});
        source.open=false;
        target.scrollIntoView({block:'center'});
      };
    }
    async function save(approve) {
      const findings=fields.map(field=>{
        const objective_index=Number(field.dataset.index);
        const original=review.findings.find(f=>f.objective_index===objective_index);
        const evidence=quotes(field);
        const status=field.querySelector('select').value;
        if(['covered','partial'].includes(status)&&!evidence.length){
          field.scrollIntoView({block:'center'});
          throw new Error('Attach a quote for “'+review.objectives[objective_index]+'” or change its coverage.');
        }
        return {objective_index,status,reason:field.querySelector('[name=reason]').value,
          confidence:original.status===status?original.confidence:0,evidence};
      }).sort((a,b)=>a.objective_index-b.objective_index);
      const saved=await reviewApi.save(review.id,findings);
      showReview(approve ? await reviewApi.approve(saved.id,saved.findings) : saved);
      if (approve) workflowTiming.finish('Transcript review', createdTime(review));
      await changed();
    }
    if (locked) body.querySelector('#package').onclick=()=>perform('Could not open the follow-up package', async()=>{showPackage(await reviewApi.draft(review.id));await changed();});
    else {
      body.querySelector('#approve-follow').onclick=async()=>{
        if(await perform('Could not approve the findings',()=>save(true))){
          body.querySelector('#package')?.click();
        }
      };
      body.querySelector('#save-findings').onclick=()=>perform('Could not save the findings', ()=>save(false));
      body.querySelector('#approve-review').onclick=()=>perform('Could not approve the findings', ()=>save(true));
    }
  }

  function showPackage(record, unsaved={}) {
    bundle = record;
    body.dataset.record='package/'+record.id;
    body.innerHTML = `<h2>Follow-up package</h2><p>${modeLabel(bundle.mode)} · ${escapeHtml(bundle.state)}</p>`+
      Object.entries(bundle.items).map(([key,item])=>`<section class="group" data-item="${escapeHtml(key)}"><label>${escapeHtml(key.replace('_',' '))} · ${escapeHtml(item.state)}
        <textarea ${item.state==='approved'?'readonly':''}>${escapeHtml(unsaved[key]??item.text)}</textarea></label>
        ${item.state==='approved'?'<button class="btn" data-copy>Copy</button>':'<button class="btn" data-save>Save draft</button> <button class="btn primary" data-approve>Approve item</button>'}</section>`).join('');
    if(root.isConnected)restoreFields(body,mountedPage);
    recordActions(record,'package',showPackage);
    body.querySelectorAll('[data-item] button').forEach(button=>button.onclick=()=>perform(button.hasAttribute('data-copy')?'Could not copy the item':button.hasAttribute('data-approve')?'Could not approve the item':'Could not save the item', async()=>{
      const section=button.closest('[data-item]'), key=section.dataset.item, text=section.querySelector('textarea').value;
      if (button.hasAttribute('data-copy')) { await navigator.clipboard.writeText(text); return; }
      const pending=Object.fromEntries([...body.querySelectorAll('[data-item]')].filter(s=>s!==section).map(s=>[s.dataset.item,s.querySelector('textarea').value]));
      const updated = await reviewApi.item(bundle.id,key,text,button.hasAttribute('data-approve'));
      if (bundle.state !== 'approved' && updated.state === 'approved') workflowTiming.finish('Package approval', createdTime(updated));
      showPackage(updated,pending);
      await changed();
    }));
  }

  perform('Could not load '+(route.kind==='package'?'the follow-up package':'transcript reviews'), async()=>{
    if (route.kind==='review') showReview(await reviewApi.read(route.id));
    else if (route.kind==='package') showPackage(await reviewApi.package(route.id));
    else await list();
  });
}
