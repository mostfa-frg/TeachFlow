function remindersView(facts, escapeHtml) {
  if (!facts?.reminders?.length) return '';
  return `<section class="panel"><h2>Prerequisites to review</h2>${facts.reminders.map(row=>
    `<p>${escapeHtml(row.session)} requires ${escapeHtml(row.missing)}.
    <button class="btn" data-action="open-session" data-id="${escapeHtml(row.missing_id)}">Open ${escapeHtml(row.missing)}</button></p>`).join('')}</section>`;
}

function skeletonView(title) {
  return `<section aria-busy="true"><h1>${title}</h1><span role="status"><span class="book-loader book-loader-inline" aria-hidden="true"></span>Loading saved records…</span>
    <div class="skeleton-list" aria-hidden="true">${'<div class="skeleton skeleton-row"></div>'.repeat(3)}</div></section>`;
}

function workspaceView(screen, course, group, escapeHtml, loadStatus = 'ready') {
  const titles = {'materials':'Materials','approvals':'Pending approvals','roadmap-list':'Session list','roadmap-progress':'Group benchmarks'};
  if (!titles[screen]) return null;
  if (loadStatus === 'loading') {
    return skeletonView(titles[screen]);
  }
  // The shared page alert supplies the error and retry button.
  if (loadStatus === 'error') return `<section><h1>${titles[screen]}</h1></section>`;
  const facts = course?.overview?.[group?.id];
  let rows = [];
  if (screen === 'materials') {
    rows = (course?.materials || []).map(m=>`<article class="group" data-key="${escapeHtml(m.id)}"><h3>${escapeHtml(m.name)}</h3><p>${escapeHtml(m.status)} · ${escapeHtml(m.errorMessage || '')}</p>
      <ul>${(m.chunks||[]).map(c=>`<li>${escapeHtml(c.locator)}</li>`).join('')}</ul></article>`);
  } else if (screen === 'approvals') {
    rows = (course?.approvals || []).map(item=>item.kind==='update' ? updateCard(item,course.apiCourseId,escapeHtml) : `<article class="group suggestion-card"><h3>${escapeHtml(item.title)}</h3><button class="btn" data-action="review-pending" data-kind="${escapeHtml(item.kind)}" data-id="${escapeHtml(item.id)}">More details</button></article>`);
  } else if (screen === 'roadmap-list') {
    rows = (course?.topics || []).map((s,i)=>`<article class="group" data-key="${escapeHtml(s.id)}"><button class="btn" data-action="open-session" data-id="${escapeHtml(s.id)}">${i+1}. ${escapeHtml(s.title)}</button>
    <p>${escapeHtml(s.description)}</p><ul>${(course.edges||[]).filter(e=>e[1]===s.id).map(e=>`<li>${escapeHtml(e[2]||'prerequisite')} from ${escapeHtml(course.topics.find(t=>t.id===e[0])?.title || e[0])}</li>`).join('')}</ul></article>`);
  } else {
    rows = (facts?.sessions || []).map(s=>`<article class="group" data-key="${escapeHtml(s.session_id)}"><h3>${escapeHtml(s.title)}</h3><p>${escapeHtml(s.state)}</p>
      <label>Target date<input type="date" value="${escapeHtml(s.target_date || '')}"></label>
      <button class="btn" data-action="save-target" data-id="${escapeHtml(s.session_id)}">Save target</button></article>`);
  }
  return `<section><h1>${titles[screen]}</h1><p>${escapeHtml(course?.name || 'Choose a course')}${group ? ' · '+escapeHtml(group.name) : ''}</p>
    ${screen==='roadmap-progress'?remindersView(facts,escapeHtml):''}<div class="${screen==='approvals'?'suggestion-grid':'groups'}">${rows.join('')||'<p>No records to show.</p>'}</div>
    ${screen==='roadmap-progress' && facts?.archived?.length ? '<h2>Archived group progress</h2>'+facts.archived.map(r=>`<p>Version ${escapeHtml(r.version)} · ${escapeHtml(r.title)} · ${escapeHtml(r.state)} · ${escapeHtml(r.completed.join(', '))}</p>`).join('') : ''}
    ${screen==='approvals'?`<details class="decision-history"><summary>Approval history</summary><ul>${(course?.history||[]).map(e=>`<li>${escapeHtml(e.timestamp)} · ${escapeHtml(e.item)} · ${escapeHtml(e.state)}${e.source_url ? `<details><summary>Evidence</summary><p>${escapeHtml(e.evidence)}</p>${sourceLink(e.source_url,escapeHtml)} · Fetched ${escapeHtml(e.fetched_at)}</details>` : ''}</li>`).join('')||'<li>No changes yet.</li>'}</ul></details>`:''}</section>`;
}

function showFixtureBanner(event) {
  const banner = document.createElement('p');
  banner.id = 'fixture-mode';
  banner.textContent = event.offlineOutline ? 'Offline demo · roadmaps use your materials · chat and review use recorded replies' : 'Synthetic demonstration · recorded provider responses';
  document.body.prepend(banner);
}
