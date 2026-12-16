const workspaceOwner = document.body.dataset.owner;
let instructorProfile = {};
if (workspaceOwner) {
  fetch('/auth/me').then(r=>r.json()).then(me=>{
    if(me.id !== workspaceOwner) location.replace('/account');
    else instructorProfile = me.profile;
  });
  window.addEventListener('pageshow', e=>{ if(e.persisted) location.reload(); });
  document.addEventListener('click', async event=>{
    const button = event.target.closest('[data-handoff]');
    if(!button) return;
    const recipient = prompt('Enter the receiving instructor’s profile ID');
    if(!recipient || !confirm('Share a copy of '+button.dataset.label+' with '+recipient+'? This includes the course description, schedule, approved plan, current progress and targets. Your original stays here. Files, transcripts and chats stay private.')) return;
    button.disabled = true;
    try {
      await apiRequest('/groups/'+button.dataset.handoff+'/handoff?recipient='+encodeURIComponent(recipient.trim()), {method:'POST'});
      notify('Handoff sent. Manage pending handoffs in Profile.');
    } catch(e) {notify(e.message)} finally {button.disabled=false}
  });
}
