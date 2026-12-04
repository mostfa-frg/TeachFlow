function suggestionSource(url, escapeHtml) {
  try {
    const link = new URL(url, location.origin);
    if (link.protocol !== 'https:' && link.origin !== location.origin) return '';
    return `<a href="${escapeHtml(link.href)}" target="_blank" rel="noopener noreferrer">View source</a>`;
  } catch { return ''; }
}

function compactFinding(row, courseId, escapeHtml, details, overview = false) {
  const evidence = (row.evidence || '').trim();
  const sentences = evidence.split(/(?<=[.!?])\s+/);
  const sentence = sentences.slice(0, overview ? 2 : 1).join(' ');
  const limit = overview ? 220 : 95;
  const preview = sentence.length > limit ? sentence.slice(0, limit - 1).replace(/\s+\S*$/, '') + '…' : sentence;
  return `<article class="group suggestion-card" data-update-course="${escapeHtml(courseId)}" data-finding="${escapeHtml(row.id)}">
    <h3>${escapeHtml(row.title)}</h3>${preview ? `<p>${escapeHtml(preview)}</p>` : ''}
    <details><summary>More details</summary>${evidence !== preview ? `<p>${escapeHtml(evidence)}</p>` : ''}${details}<p role="status"></p></details></article>`;
}

function suggestionCard(row, courseId, escapeHtml, overview = false) {
  const p = row.proposal;
  const kind = row.tool || row.kind;
  const status = row.state === 'accepted' ? 'approved' : row.state;
  const action = p?.action === 'insert_session' ? 'Insert session after' : 'Add content to';
  const edit = ['insert_session','append_content'].includes(p?.action);
  const decision = row.state === 'pending' ? '<button class="btn" data-decision="accepted">Approve</button> <button class="btn" data-decision="dismissed">Dismiss</button>' : '';
  return compactFinding(row, courseId, escapeHtml, `<p>${kind==='plan'?'Plan improvement':'New technology'} · ${escapeHtml(status)}</p>
    ${p?.target_note?`<p>${escapeHtml(p.target_note)}</p>`: ''}${edit?`<p>${action} ${escapeHtml(p.target_title || p.session_id)}</p>`:''}
    ${p?`<p class="proposal-content">${escapeHtml(p.content)}</p>`:''}<p>${suggestionSource(row.source_url,escapeHtml)}</p>${decision}`, overview);
}

function suggestionsPage(course,escapeHtml) {
  if (!course) return '<section><h1>Suggestions</h1><div data-source-tools></div><div data-interests></div><p>Select a course to generate suggestions.</p></section>';
  const rows = course.suggestions || [];
  const later = r => r.proposal?.action==='later' || r.state==='later';
  const groups = new Map();
  for (const row of rows) {
    const interest = row.interest || null;
    if (!groups.has(interest)) groups.set(interest, []);
    groups.get(interest).push(row);
  }
  const cards = items => `<div class="suggestion-grid">${items.map(row=>suggestionCard(row,course.id,escapeHtml,true)).join('')}</div>`;
  const sections = [...groups].sort(([a],[b]) => a === null ? 1 : b === null ? -1 : a.localeCompare(b)).map(([interest, items]) => {
    const pending = items.filter(r=>r.state==='pending' && !later(r));
    const saved = items.filter(later);
    const history = items.filter(r=>!later(r) && ['accepted','dismissed'].includes(r.state));
    return `<section class="suggestion-interest"><h2>${escapeHtml(interest || 'General course suggestions')}</h2>
      ${pending.length ? cards(pending) : ''}
      ${saved.length ? '<h3>Later</h3>'+cards(saved) : ''}
      ${history.length ? '<details class="decision-history"><summary>Decision history</summary>'+cards(history)+'</details>' : ''}</section>`;
  });
  return `<section><h1>Suggestions</h1><div data-source-tools></div><div class="suggestion-toolbar"><div data-interests></div><button class="btn primary" data-action="generate-suggestions" ${pendingSuggestions.has(course.id)?'disabled aria-busy="true"':''}>${pendingSuggestions.has(course.id)?bookLoaderIcon+'Generating suggestions…':'Generate suggestions'}</button></div>
    ${sections.join('') || '<p>No suggestions yet.</p>'}</section>`;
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
    const summary = result.created ? `${result.created} new suggestion${result.created===1?'':'s'} saved.` : 'No new suggestions this time.';
    const issues = (result.warnings || []).filter(message => message.startsWith('Could not read '));
    notify([summary, ...issues].join(' '));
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
  root.innerHTML = `<fieldset class="interest-editor" disabled>
    <form class="interest-entry"><input id="public-interest" aria-label="Technology, topic or blog" placeholder="Enter a public interest" required maxlength="200" autocomplete="off">
    <button type="submit" class="btn">Add interest</button>
    <button type="button" class="btn" data-toggle aria-expanded="false" aria-controls="saved-interests">Show all interests</button></form>
    <div id="saved-interests" hidden><ul aria-label="Saved interests"></ul>
    <small>Shared across your courses. Enabled Brave and Keenable searches use these public interests.</small></div></fieldset>
    <p role="status">Loading interests…</p>`;
  const editor = root.querySelector('fieldset'), list = editor.querySelector('ul');
  const form = editor.querySelector('form'), input = form.querySelector('input');
  const toggle = editor.querySelector('[data-toggle]'), panel = editor.querySelector('#saved-interests');
  const status = root.querySelector('[role=status]'), path = '/instructor/interests';
  let saved = [];
  toggle.onclick = () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
    toggle.textContent = panel.hidden ? 'Show all interests' : 'Hide interests';
  };

  async function save(values, removing = false) {
    editor.disabled = true;
    try {
      saved = (await jsonRequest(path, 'PUT', {interests:values})).interests;
      if (!removing) input.value = '';
      renderList();
      status.textContent = removing ? 'Interest removed.' : 'Interest saved.';
    } catch (error) { status.textContent = error.message; }
    finally { editor.disabled = false; (removing ? toggle : input).focus(); }
  }

  function renderList() {
    list.replaceChildren();
    for (const interest of saved) {
      const row = document.createElement('li'), button = document.createElement('button');
      row.textContent = interest;
      button.type = 'button';
      button.textContent = '×';
      button.setAttribute('aria-label', 'Remove ' + interest);
      button.onclick = () => save(saved.filter(value => value !== interest), true);
      row.append(button);
      list.append(row);
    }
    if (!saved.length) {
      const empty = document.createElement('li');
      empty.textContent = 'No saved interests yet.';
      list.append(empty);
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    const term = input.value.trim();
    if (!term) { status.textContent = 'Enter an interest first.'; return; }
    save([...saved, term]);
  };
  try {
    saved = (await apiRequest(path)).interests;
    renderList();
    editor.disabled = false;
    status.textContent = '';
  } catch (error) { status.textContent = error.message; }
}

async function mountSourceTools(root) {
  if (!root) return;
  root.innerHTML = `<fieldset class="source-tools" disabled>
    <legend>Search sources</legend>
    <label><input type="checkbox" role="switch" name="github_trending"> GitHub Trending</label>
    <label><input type="checkbox" role="switch" name="web_search"> Brave Search</label>
    <label><input type="checkbox" role="switch" name="keenable_search"> Keenable Search</label>
    </fieldset><p class="source-status" role="status"></p>`;
  const field = root.querySelector('fieldset');
  const status = root.querySelector('[role=status]');
  const generate = root.parentElement.querySelector('[data-action="generate-suggestions"]');
  const path = '/instructor/suggestion-tools';
  function display(settings) {
    for (const input of field.querySelectorAll('input')) input.checked = settings[input.name];
    const messages = [];
    if (settings.web_search && !settings.brave_configured) messages.push('Set BRAVE_SEARCH_API_KEY on the server to use Brave Search.');
    if (settings.keenable_search && !settings.keenable_configured) messages.push('Set KEENABLE_API_KEY on the server to use Keenable Search.');
    status.textContent = messages.join(' ');
  }
  try {
    display(await apiRequest(path));
    field.disabled = false;
  } catch (error) { status.textContent = error.message; }
  field.onchange = async event => {
    const input = event.target;
    field.disabled = true;
    if (generate) generate.disabled = true;
    try {
      display(await jsonRequest(path + '/' + input.name, 'PUT', {enabled:input.checked}));
    } catch (error) {
      input.checked = !input.checked;
      status.textContent = error.message;
    } finally {
      field.disabled = false;
      if (generate) generate.disabled = generate.getAttribute('aria-busy') === 'true';
      input.focus();
    }
  };
}
