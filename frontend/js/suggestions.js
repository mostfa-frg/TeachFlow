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
    <p>${escapeHtml(row.evidence)}</p>${edit?`<p>${action} ${escapeHtml(p.target_title || p.session_id)}</p>`:''}
    ${p?`<p>${escapeHtml(p.content)}</p>`:''}<p>${suggestionSource(row.source_url,escapeHtml)}</p>${decision}<p role="status"></p></article>`;
}

function suggestionsPage(course,escapeHtml) {
  if (!course) return '<h1>Suggestions</h1><p>Select a course first.</p>';
  const rows = course.suggestions || [];
  const later = r => r.proposal?.action==='later' || r.state==='later';
  const cards = items => items.map(r=>suggestionCard(r,course.id,escapeHtml)).join('');
  return `<section><h1>Suggestions</h1><button class="btn" data-action="generate-suggestions">Generate suggestions</button>
    <h2>For review</h2>${cards(rows.filter(r=>r.state==='pending' && !later(r)))||'<p>No pending suggestions.</p>'}
    <h2>Later</h2>${cards(rows.filter(later))||'<p>No ideas saved for later.</p>'}
    <h2>Decisions</h2>${cards(rows.filter(r=>!later(r) && ['accepted','dismissed'].includes(r.state)))||'<p>No decisions yet.</p>'}</section>`;
}

function latestSuggestions(course,escapeHtml) {
  const approved = (course.suggestions||[]).filter(r=>r.state==='accepted')
    .sort((a,b)=>String(b.decided_at).localeCompare(String(a.decided_at))).slice(0,3);
  return `<section class="panel"><h2>Latest approved suggestions</h2>${approved.length?`<ul>${approved.map(r=>`<li>${escapeHtml(r.title)}</li>`).join('')}</ul>`:'<p>No approved suggestions yet.</p>'}<button class="btn" data-action="suggestions">View suggestions</button></section>`;
}

async function mountInterests(root) {
  if (!root) return;
  root.innerHTML = `<h2>Your public interests</h2><form>
    <label>Technologies, topics and blogs (one per line)<textarea name="interests" disabled></textarea></label>
    <p>Suggestions uses these interests across your courses. Enabled Brave searches send these terms to Brave.</p>
    <button type="submit" class="btn" disabled>Save interests</button><p role="status"></p></form>`;
  const form = root.querySelector('form');
  const {interests} = form.elements;
  const button = form.querySelector('button');
  const status = form.querySelector('[role=status]');
  const path = '/instructor/interests';
  try {
    interests.value = (await apiRequest(path)).interests.join('\n');
    interests.disabled = button.disabled = false;
  } catch (error) { status.textContent = error.message; }
  form.onsubmit = async event => {
    event.preventDefault();
    interests.disabled = button.disabled = true;
    try {
      const values = interests.value.split('\n').map(s => s.trim()).filter(Boolean);
      const saved = await jsonRequest(path, 'PUT', {interests:values});
      interests.value = saved.interests.join('\n');
      status.textContent = 'Interests saved.';
    } catch (error) { status.textContent = error.message; }
    finally { interests.disabled = button.disabled = false; }
  };
}
