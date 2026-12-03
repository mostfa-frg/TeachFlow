function suggestionSource(url, escapeHtml) {
  try {
    const link = new URL(url, location.origin);
    if (link.protocol !== 'https:' && link.origin !== location.origin) return '';
    return `<a href="${escapeHtml(link.href)}" target="_blank" rel="noopener noreferrer">View source</a>`;
  } catch { return ''; }
}

function suggestionCard(row, courseId, escapeHtml) {
  const p = row.proposal;
  const kind = row.tool || row.kind;
  const status = row.state === 'accepted' ? 'approved' : row.state;
  const action = p?.action === 'insert_session' ? 'Insert session after' : 'Add content to';
  const edit = ['insert_session','append_content'].includes(p?.action);
  const decision = row.state === 'pending' ? '<button class="btn" data-decision="accepted">Approve</button> <button class="btn" data-decision="dismissed">Dismiss</button>' : '';
  return `<article class="group" data-update-course="${escapeHtml(courseId)}" data-finding="${escapeHtml(row.id)}">
    <h3>${escapeHtml(row.title)}</h3><p>${kind==='plan'?'Plan improvement':'New technology'} · ${escapeHtml(status)}</p>
    <p>${escapeHtml(row.evidence)}</p>${p?.target_note?`<p>${escapeHtml(p.target_note)}</p>`: ''}${edit?`<p>${action} ${escapeHtml(p.target_title || p.session_id)}</p>`:''}
    ${p?`<p>${escapeHtml(p.content)}</p>`:''}<p>${suggestionSource(row.source_url,escapeHtml)}</p>${decision}<p role="status"></p></article>`;
}

function suggestionsPage(course,escapeHtml) {
  if (!course) return '<h1>Suggestions</h1><p>Select a course first.</p>';
  const rows = course.suggestions || [];
  const later = r => r.proposal?.action==='later' || r.state==='later';
  const cards = items => items.map(r=>suggestionCard(r,course.id,escapeHtml)).join('');
  return `<section><h1>Suggestions</h1><button class="btn primary" data-action="generate-suggestions" ${pendingSuggestions.has(course.id)?'disabled aria-busy="true"':''}>${pendingSuggestions.has(course.id)?bookLoaderIcon+'Generating suggestions…':'Generate suggestions'}</button>
    <h2>For review</h2>${cards(rows.filter(r=>r.state==='pending' && !later(r)))||'<p>No pending suggestions.</p>'}
    <h2>Later</h2>${cards(rows.filter(later))||'<p>No ideas saved for later.</p>'}
    <h2>Decisions</h2>${cards(rows.filter(r=>!later(r) && ['accepted','dismissed'].includes(r.state)))||'<p>No decisions yet.</p>'}</section>`;
}

function latestSuggestions(course,escapeHtml) {
  const approved = (course.suggestions||[]).filter(r=>r.state==='accepted')
    .sort((a,b)=>String(b.decided_at).localeCompare(String(a.decided_at))).slice(0,3);
  return `<section class="panel"><h2>Latest approved suggestions</h2>${approved.length?`<ul>${approved.map(r=>`<li>${escapeHtml(r.title)}</li>`).join('')}</ul>`:'<p>No approved suggestions yet.</p>'}<button class="btn" data-action="suggestions">View suggestions</button></section>`;
}

const pendingSuggestions = new Set();

async function generateSuggestions(button, course, {loadBackendCourses, notify, reportFailure, selectedCourse}) {
  if (!course || pendingSuggestions.has(course.id)) return;
  pendingSuggestions.add(course.id);
  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  showBookWait(button, 'Generating suggestions…');
  try {
    const result = await apiRequest('/courses/'+course.id+'/suggestions/generate', {method:'POST'});
    await loadBackendCourses(true);
    notify(result.created ? `${result.created} new suggestion${result.created===1?'':'s'} saved.` : 'No new suggestions this time.');
  } catch (error) {
    reportFailure('Could not generate suggestions', error);
  } finally {
    pendingSuggestions.delete(course.id);
    if (selectedCourse()?.id === course.id) {
      const current = document.querySelector('[data-action="generate-suggestions"]');
      if (current) {
        current.disabled = false;
        current.removeAttribute('aria-busy');
        current.textContent = 'Generate suggestions';
      }
    }
  }
}

async function mountInterests(root) {
  if (!root) return;
  root.innerHTML = `<h2>Your public interests</h2>
    <p>Suggestions uses these interests across your courses. Enabled Brave searches send them to Brave.</p>
    <fieldset class="interest-editor" disabled><ul aria-label="Saved interests"></ul>
    <form><label for="public-interest">Technology, topic or blog</label>
    <div class="interest-entry"><input id="public-interest" required maxlength="200" autocomplete="off">
    <button type="submit" class="btn">Add interest</button><button type="button" class="btn" data-cancel hidden>Cancel</button></div></form></fieldset>
    <p role="status">Loading interests…</p>`;
  const editor = root.querySelector('fieldset'), list = editor.querySelector('ul');
  const form = editor.querySelector('form'), input = form.querySelector('input');
  const submit = form.querySelector('[type=submit]'), cancel = form.querySelector('[data-cancel]');
  const status = root.querySelector('[role=status]'), path = '/instructor/interests';
  let saved = [], editing = -1;

  function reset() {
    editing = -1;
    input.value = '';
    submit.textContent = 'Add interest';
    cancel.hidden = true;
  }

  async function save(values) {
    editor.disabled = true;
    status.textContent = 'Saving…';
    try {
      saved = (await jsonRequest(path, 'PUT', {interests:values})).interests;
      reset();
      renderList();
      status.textContent = 'Interests saved.';
    } catch (error) { status.textContent = error.message; }
    finally { editor.disabled = false; input.focus(); }
  }

  function renderList() {
    list.replaceChildren();
    for (const [index, interest] of saved.entries()) {
      const row = document.createElement('li'), name = document.createElement('strong');
      name.textContent = interest;
      row.append(name);
      for (const action of ['Edit', 'Remove']) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = action;
        button.setAttribute('aria-label', action + ' ' + interest);
        button.onclick = () => {
          if (action === 'Remove') return save(saved.filter((_, i) => i !== index));
          editing = index;
          input.value = interest;
          submit.textContent = 'Save change';
          cancel.hidden = false;
          input.focus();
        };
        row.append(button);
      }
      list.append(row);
    }
    if (!saved.length) {
      const empty = document.createElement('li');
      empty.textContent = 'No saved interests yet.';
      list.append(empty);
    }
  }
  cancel.onclick = () => { reset(); input.focus(); };
  form.onsubmit = event => {
    event.preventDefault();
    const term = input.value.trim();
    if (!term) { status.textContent = 'Enter an interest first.'; return; }
    const values = [...saved];
    if (editing < 0) values.push(term);
    else values[editing] = term;
    save(values);
  };
  try {
    saved = (await apiRequest(path)).interests;
    renderList();
    editor.disabled = false;
    status.textContent = '';
  } catch (error) { status.textContent = error.message; }
}
