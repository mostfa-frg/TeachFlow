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
    } catch (error) {
      status.textContent = reportFailure(label,error) + ' ';
      const retry = document.createElement('button');
      retry.textContent = 'Retry';
      retry.onclick = () => perform(label,lastAction);
      status.append(retry);
    } finally { body.inert = false; }
  }
  // SQLite returns UTC timestamps without an offset.
  const createdTime = record => Date.parse(record.created_at && /(?:Z|[+-]\d\d:\d\d)$/.test(record.created_at)
    ? record.created_at : record.created_at + 'Z');
  const modeLabel = mode => mode==='manual' ? 'Manual review draft' : 'AI-generated proposal';
  async function list() {
    const rows = await reviewApi.list(route.group,route.session);
    body.innerHTML = `<h2>Session transcripts</h2><label>Synthetic transcript (TXT, MD, VTT or SRT, up to 100 KB)
      <input id="transcript-file" type="file" accept=".txt,.md,.vtt,.srt"></label><button type="button" class="btn" id="upload-transcript">Review transcript</button>
      <details class="update-finding"><summary>Import automatically from a local folder</summary>
      <p>With the transcript inbox enabled, save an export in the inbox subfolder below. New files appear here as manual review drafts.</p>
      <p><code>${escapeHtml(route.group)}/${escapeHtml(route.session)}/</code></p></details>
      ${rows.map(r=>`<p><button class="btn" data-review="${escapeHtml(r.id)}">${escapeHtml(r.filename)} · ${escapeHtml(r.state)}</button></p>`).join('')||'<p>No transcript reviews yet.</p>'}`;
    body.querySelector('#upload-transcript').onclick = () => perform('Could not review the transcript', async()=>{
      const file = body.querySelector('input').files[0];
      if (!file) throw new Error('Choose a transcript first.');
      showReview(await reviewApi.upload(route.group,route.session,file));
      await changed();
    });
    body.querySelectorAll('[data-review]').forEach(b=>b.onclick=()=>perform('Could not open the transcript review', async()=>showReview(await reviewApi.read(b.dataset.review))));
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
    body.innerHTML = `<h2>${escapeHtml(review.title)} · transcript review</h2><p>${modeLabel(review.mode)} · ${escapeHtml(review.state)}</p>
      ${review.notice ? `<p role="status">${escapeHtml(review.notice)}</p>` : ''}
      <details><summary>Transcript · ${escapeHtml(review.filename)}</summary><pre style="white-space:pre-wrap">${escapeHtml(review.transcript)}</pre></details>
      ${review.findings.map(f=>`<fieldset class="group" data-index="${f.objective_index}" ${locked?'disabled':''}><legend>${escapeHtml(review.objectives[f.objective_index])}</legend>
      <label>Coverage<select name="status">${['covered','partial','not observed','unclear'].map(k=>`<option ${f.status===k?'selected':''}>${k}</option>`).join('')}</select></label>
      <label>Evidence reasoning<textarea name="reason" maxlength="600">${escapeHtml(f.reason || '')}</textarea></label>
      <label>Confidence (0–1)<input name="confidence" type="number" step="0.01" min="0" max="1" value="${f.confidence}"></label>
      <div>${f.evidence.length?f.evidence.map(e=>`<blockquote>${escapeHtml(e.snippet)} <small>(${escapeHtml(evidencePosition(e,review.cues))}chars ${e.start}–${e.end})</small></blockquote>`).join(''):'No evidence found.'}</div>
      ${locked?'':`<label><input type="checkbox" name="confirmed"> Confirm this finding</label><button type="button" data-attach>Attach selected transcript text</button><label>Evidence ranges, one start:end per line<textarea name="ranges" placeholder="0:35">${f.evidence.map(e=>e.start+':'+e.end).join('\n')}</textarea></label>`}</fieldset>`).join('')}
      ${locked?'<button class="btn primary" id="package">Open follow-up package</button>':'<button class="btn" id="save-findings">Save findings</button> <button class="btn primary" id="approve-review">Approve findings</button>'}`;
    if(root.isConnected)restoreFields(body,mountedPage);
    recordActions(record,"review",showReview);
    const transcript = body.querySelector('pre');
    // HTML parsing normalizes CRLF. Restore the stored text before computing offsets.
    transcript.textContent = review.transcript;
    let selectedRange;
    transcript.onmouseup = transcript.onkeyup = () => {
      const selection = window.getSelection();
      selectedRange = null;
      if (!selection.rangeCount || selection.isCollapsed) return;
      const range = selection.getRangeAt(0);
      if (!transcript.contains(range.commonAncestorContainer)) return;
      const prefix = range.cloneRange();
      prefix.selectNodeContents(transcript);
      prefix.setEnd(range.startContainer, range.startOffset);
      const start = Array.from(prefix.toString()).length;
      selectedRange = start + ':' + (start + Array.from(range.toString()).length);
    };
    body.querySelectorAll('[data-attach]').forEach(button => button.onclick = () => {
      if (!selectedRange) { status.textContent = 'Select a passage in the transcript first.'; return; }
      const field = button.closest('fieldset');
      const ranges = field.querySelector('[name=ranges]');
      ranges.value = [ranges.value, selectedRange].filter(Boolean).join('\n');
      field.querySelector('[name=confirmed]').checked = false;
    });
    body.querySelectorAll('fieldset').forEach(field => field.oninput = event => {
      if (event.target.name !== 'confirmed') field.querySelector('[name=confirmed]').checked = false;
    });
    async function save(approve) {
      if (approve && body.querySelector('[name=confirmed]:not(:checked)')) throw new Error('Confirm each finding first.');
      const findings = [...body.querySelectorAll('fieldset')].map(field=>{
        const evidence=field.querySelector('[name=ranges]').value.split(/\n/).filter(s=>s.trim()).map(range=>{
          if (!/^\d+:\d+$/.test(range.trim())) throw new Error('Enter each evidence range as start:end.');
          const [start,end] = range.trim().split(':').map(Number);
          return {start,end,snippet:Array.from(review.transcript).slice(start,end).join('')};
        });
        return {objective_index:Number(field.dataset.index),status:field.querySelector('select').value,
          reason:field.querySelector('[name=reason]').value, confidence:Number(field.querySelector('[name=confidence]').value),evidence};
      });
      const saved=await reviewApi.save(review.id,findings);
      showReview(approve ? await reviewApi.approve(saved.id,saved.findings) : saved);
      if (approve) workflowTiming.finish('Transcript review', createdTime(review));
      await changed();
    }
    if (locked) body.querySelector('#package').onclick=()=>perform('Could not open the follow-up package', async()=>{showPackage(await reviewApi.draft(review.id));await changed();});
    else {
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
