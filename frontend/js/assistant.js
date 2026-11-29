const chatStorage = 'teachflow.instructor.chats.v1';
let chatHistory;
try { chatHistory = JSON.parse(localStorage.getItem(chatStorage)) || []; }
catch { chatHistory = []; }
if (!Array.isArray(chatHistory)) chatHistory = [];
const pendingChats = new Set();
const activeChats = new Map();

function mountAssistant(root, course, group, escape, reportFailure, general = false) {
  const courseId = general ? null : course?.apiCourseId || null;
  const groupId = courseId ? group?.id || null : null;
  const context = courseId ? courseId + '/' + (groupId || '') : 'general';
  const scope = courseId ? [course.name, group?.name].filter(Boolean).join(' · ') : 'General teaching';
  const matching = () => chatHistory.filter(t => t.context === context);
  function save() {
    try { localStorage.setItem(chatStorage, JSON.stringify(chatHistory)); }
    catch { reportFailure('Chat history could not be saved', new Error('Browser storage is full or unavailable.')); }
  }
  function newChat() {
    return {id:crypto.randomUUID(), context, turns:[], draft:''};
  }
  let thread = matching().find(t => t.id === activeChats.get(context)) || matching()[0] || newChat();
  function remember(t) {
    if (!chatHistory.includes(t)) chatHistory.unshift(t);
    save();
  }
  function paint() {
    activeChats.set(context, thread.id);
    root.innerHTML = `<div class="chat-header"><div><h1>Instructor Assistant</h1><p>${escape(scope)}</p></div>
    ${course?.apiCourseId ? `<button class="btn" data-scope>${general ? 'Use selected course' : 'Open general chat'}</button>` : ''}</div>
    <div class="chat-layout"><aside class="chat-history"><button class="btn" data-new>+ New chat</button><h2>Chat history</h2>
    ${matching().map(t=>`<button class="thread-link" data-thread="${escape(t.id)}" aria-pressed="${t===thread}">${escape(t.turns[0]?.question || t.draft || 'New chat')}</button>`).join('') || '<p class="small muted">Your conversations appear here.</p>'}</aside>
    <div class="chat-main"><div id="chat-log" role="log" aria-live="polite">
    ${thread.turns.map(turn=>`<article class="chat-user"><strong>You</strong><p>${escape(turn.question)}</p></article>
    <article class="chat-response"><strong>Instructor Assistant</strong><p>${escape(turn.answer)}</p>
    ${turn.references?.length?`<details><summary>Sources (${turn.references.length})</summary><ol>${turn.references.map(r=>`<li>${escape(r.label)}<blockquote>${escape(r.text)}</blockquote></li>`).join('')}</ol></details>`:''}</article>`).join('') ||
    '<div class="chat-empty"><h2>What are you teaching?</h2><p>Ask for a lesson plan, a practice activity, or help with your selected course.</p></div>'}
    </div><form><label for="chat-question">Question</label><textarea id="chat-question" name="question" required maxlength="1500" placeholder="Ask your instructor assistant…"></textarea><div class="chat-actions"><span role="status"></span><button class="btn primary">Ask</button></div></form></div></div>`;
    const form=root.querySelector('form'), field=form.elements.question, status=root.querySelector('[role=status]');
    const log=root.querySelector('[role=log]');
    const toggle=root.querySelector('[data-scope]');
    if(toggle)toggle.onclick=()=>mountAssistant(root,course,group,escape,reportFailure,!general);
    const busy=pendingChats.has(thread.id);
    if(busy)log.insertAdjacentHTML('beforeend',`<article class="chat-user"><strong>You</strong><p>${escape(thread.draft)}</p></article>`);
    field.value=busy?'':thread.draft;field.readOnly=busy;
    form.querySelector('button').disabled=busy;
    if(busy)status.textContent='Preparing a reply…';
    field.oninput=()=>{thread.draft=field.value;remember(thread);};
    field.onkeydown=e=>{
      if(e.key==='Enter' && !e.shiftKey && !e.isComposing){e.preventDefault();if(!pendingChats.has(thread.id))form.requestSubmit();}
    };
    root.querySelector('[data-new]').onclick=()=>{thread=newChat();paint();root.querySelector('textarea').focus();};
    root.querySelectorAll('[data-thread]').forEach(button=>button.onclick=()=>{
      thread=matching().find(t=>t.id===button.dataset.thread);paint();
    });
    log.scrollTop=log.scrollHeight;
    form.onsubmit=async event=>{
      event.preventDefault();
      const current=thread, question=field.value.trim();
      if(!question || pendingChats.has(current.id))return;
      const history=current.turns.slice(-6).map(t=>({question:t.question,answer:Array.from(t.answer).slice(0,4000).join('')}));
      current.draft=field.value;remember(current);
      pendingChats.add(current.id);paint();
      try{
        const result=await askInstructor(courseId,groupId,question,history);
        current.turns.push({question,answer:result.answer,references:result.references});
        if(current.draft.trim()===question)current.draft='';
        remember(current);
      }catch(error){
        reportFailure('Could not answer your question',error);
        current.retryMessage=error.message+' Press Ask to retry.';
      }finally{
        pendingChats.delete(current.id);
        window.dispatchEvent(new CustomEvent('teachflow-chat-update',{detail:current.id}));
      }
    };
    if(thread.retryMessage){status.textContent=thread.retryMessage;delete thread.retryMessage;}
  }
  // Navigation can remount the chat while its completion is in flight.
  root._chatRefresh=event=>{if(thread.id===event.detail){paint();root.querySelector('textarea').focus();}};
  paint();
}
window.addEventListener('teachflow-chat-update',event=>document.querySelector('#assistant-workspace')?._chatRefresh?.(event));
