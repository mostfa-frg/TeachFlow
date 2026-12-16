const workspaceOwner = document.body.dataset.owner;
let instructorProfile = {};

if (workspaceOwner) {
  fetch('/auth/me').then(response => response.json()).then(me => {
    if (me.id !== workspaceOwner) location.replace('/account');
    else instructorProfile = me.profile;
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-handoff]');
    if (!button) return;
    const dialog = document.createElement('dialog');
    dialog.className = 'panel handoff';
    dialog.setAttribute('aria-labelledby', 'handoff-heading');
    dialog.innerHTML = `<form class="form">
      <div class="eyebrow">Group handoff</div>
      <h2 id="handoff-heading"></h2>
      <p>Share the schedule, course description, approved roadmap, current progress and targets. The recipient gets an independent copy after accepting.</p>
      <p class="muted">Your original stays here. Other groups, files, transcripts and chats stay private.</p>
      <label>Recipient’s instructor ID
        <input name="recipient" required autocomplete="off" maxlength="36" placeholder="Ask them to copy their ID from Profile">
      </label>
      <p role="alert"></p>
      <button class="btn" type="button">Cancel</button>
      <button class="btn primary" type="submit">Send handoff</button>
    </form>`;
    dialog.querySelector('h2').textContent = button.dataset.label;
    dialog.querySelector('[type=button]').onclick = () => dialog.close();
    dialog.onclose = () => dialog.remove();
    dialog.querySelector('form').onsubmit = async event => {
      event.preventDefault();
      const recipient = event.target.elements.recipient.value.trim();
      const send = event.submitter;
      send.disabled = true;
      try {
        await apiRequest('/groups/'+button.dataset.handoff+'/handoff?recipient='+encodeURIComponent(recipient), {method:'POST'});
        dialog.close();
        notify('Handoff sent. Manage pending handoffs in Profile.');
      } catch (error) {
        dialog.querySelector('[role=alert]').textContent = error.message;
        send.disabled = false;
      }
    };
    document.body.append(dialog);
    dialog.showModal();
  });
}
