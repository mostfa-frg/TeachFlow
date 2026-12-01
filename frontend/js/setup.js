const teachingDays = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];

function timeFields(group, escapeHtml) {
  return `<label>Weekday<select data-gfield="weekday">
    <option value="">Unscheduled</option>${teachingDays.map(day =>
      `<option ${day === group.weekday ? 'selected' : ''}>${day}</option>`).join('')}</select></label>
    <label>Start time (24-hour)<input type="text" placeholder="HH:MM" maxlength="5" pattern="([01][0-9]|2[0-3]):[0-5][0-9]" data-gfield="startTime" value="${escapeHtml(group.startTime || '')}"></label>`;
}

function calendarImportPanel(state, escapeHtml, groupCard) {
  const preview = state.calendarPreview;
  return `<section class="schedule-import"><div class="schedule-import-head"><div><strong>Import a schedule</strong><div class="small muted">ICS calendar or CSV file</div></div><label class="btn schedule-picker">Choose schedule<input type="file" id="calendar-file" accept=".ics,.csv"></label></div>
    <p class="small">Times use the clock shown in the file. Check the weekday and time before confirming.</p>
    <div role="status">${escapeHtml(state.calendarMessage || '')}</div>
    ${preview ? `<h3>Review imported groups</h3>
    ${preview.errors.map(e=>`<p role="alert">Row ${e.row}: ${escapeHtml(e.message)}</p>`).join('')}
    <div class="groups">${preview.groups.map(groupCard).join('')}</div>
    <button class="btn" data-action="confirm-calendar" ${preview.groups.length ? '' : 'disabled'}>Confirm groups</button>
    <button class="btn" data-action="dismiss-calendar">Dismiss preview</button>` : ''}</section>`;
}

function calendarGroup(row) {
  return {id: crypto.randomUUID(), name: row.name, schedule: row.schedule_description || '',
    duration: row.session_duration_minutes, weekday: row.weekday, startTime: row.start_time, startDate: row.start_date};
}
