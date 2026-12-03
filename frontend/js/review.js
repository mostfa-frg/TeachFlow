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
      retry.className = 'btn';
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
    body.innerHTML = `<header class="transcript-heading"><h1>Session transcripts</h1><p data-session-name></p></header>
      <div class="transcript-imports">
        <section class="transcript-card"><h2>Import a transcript</h2>
          <p>Select a TXT, MD, VTT or SRT file up to 100 KB. Review it against this session’s objectives.</p>
          <label class="btn primary transcript-picker">Import transcript<input id="transcript-file" type="file" accept=".txt,.md,.vtt,.srt"></label>
          <div class="transcript-selection" hidden><span data-filename></span> <button type="button" class="btn" id="upload-transcript">Review transcript</button></div>
        </section>
        <section class="transcript-card transcript-auto"><h2>Automatic folder import</h2>
          <p>Save exports to this session’s folder. TeachFlow picks them up while it’s running and creates local review drafts.</p>
          <details open><summary>Folder setup</summary><div data-folder-guide role="region" aria-label="Folder setup instructions">Checking inbox settings…</div></details>
        </section>
      </div>
      <section class="transcript-reviews"><header><h2>Transcript reviews</h2><button type="button" class="btn" data-refresh>Refresh reviews</button></header>
      <div data-review-list></div></section>`;
    const reviews = body.querySelector('[data-review-list]');
    function showRows(rows) {
      reviews.innerHTML = rows.map(r=>`<button class="btn transcript-record" data-review="${escapeHtml(r.id)}"><strong>${escapeHtml(r.filename)}</strong><span>${escapeHtml(r.state)}</span></button>`).join('') || '<p>Your imported transcripts will appear here.</p>';
    }
    showRows(rows);
    const picker = body.querySelector('#transcript-file');
    const upload = body.querySelector('#upload-transcript');
    picker.onchange = () => {
      const file = picker.files[0];
      body.querySelector('.transcript-selection').hidden = !file;
      body.querySelector('[data-filename]').textContent = file?.name || '';
    };
    upload.onclick = () => {
      const file = picker.files[0];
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
    const guide = body.querySelector('[data-folder-guide]');
    const caption = body.querySelector('[data-session-name]');
    const path = '/groups/'+route.group+'/sessions/'+route.session+'/transcript-folder';
    async function setup(method) {
      try {
        const info = await apiRequest(path, {method});
        caption.textContent = info.group + ' · ' + info.session;
        const ready = info.state === 'ready';
        const first = info.state === 'disabled'
          ? 'Create an inbox folder on the computer running TeachFlow. Set its path in the project’s <code>.env</code>, for example <code>TRANSCRIPT_WATCH_DIR=C:/TeachFlow/Transcripts</code>. Restart TeachFlow and reopen this session.'
          : info.state === 'missing' ? 'Create the configured inbox folder: <code>'+escapeHtml(info.path)+'</code>. Then refresh this page.'
          : 'Your transcript inbox is configured.';
        guide.innerHTML = `<ol><li>${first}</li><li>${ready?'Copy the folder path. Its two IDs identify this group and session so each export goes to the right review.':'Choose <strong>Create session folder</strong> once the inbox is configured.'}
          ${info.state === 'unprepared'?'<button type="button" class="btn" data-prepare>Create session folder</button>':''}
          ${ready?'<label>Session folder path<input readonly data-path></label><button class="btn" type="button" data-copy>Copy folder path</button>':''}
          </li><li>Set your transcription app’s export location to that folder, or save finished transcripts there. After a few seconds, select <strong>Refresh reviews</strong> to see new drafts.</li></ol>
          <p class="folder-feedback" role="status"></p>`;
        const prepare = guide.querySelector('[data-prepare]');
        if (prepare) prepare.onclick = () => {prepare.disabled=true; setup('POST');};
        if (ready) {
          const field = guide.querySelector('[data-path]');
          field.value = info.path;
          guide.querySelector('[data-copy]').onclick = async () => {
            try {
              await navigator.clipboard.writeText(info.path);
              guide.querySelector('[role=status]').textContent = 'Folder path copied.';
            } catch {
              field.focus(); field.select();
              guide.querySelector('[role=status]').textContent = 'The path is selected. Use your copy shortcut.';
            }
          };
        }
      } catch (error) {
        guide.textContent = error.message + ' ';
        const retry = document.createElement('button');
        retry.type='button'; retry.className='btn'; retry.textContent='Retry folder setup';
        retry.onclick=()=>setup('GET'); guide.append(retry);
      }
    }
    await setup('GET');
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
