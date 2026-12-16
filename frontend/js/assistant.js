const chatStorage = 'teachflow.instructor.chats.v1'+(workspaceOwner||'');
let chatHistory;
try { chatHistory = JSON.parse((workspaceOwner?sessionStorage:localStorage).getItem(chatStorage)) || []; }
catch { chatHistory = []; }
if (!Array.isArray(chatHistory)) chatHistory = [];
const pendingChats = new Set();
const activeChats = new Map();

function mountAssistant(root, courses, escapeHtml, reportFailure, previewEdit, enhanceSelects, context = 'general', threadId = null) {
  const scopes = new Map([['general', 'General chat']]);
  for (const course of courses.filter(c => c.apiCourseId)) {
    scopes.set(course.apiCourseId + '/', course.name);
    for (const group of course.groups || []) {
      scopes.set(course.apiCourseId + '/' + group.id, course.name + ' · ' + group.name);
    }
  }
  const scope = scopes.get(context) || 'Saved conversation';
  const courseId = context === 'general' ? null : context.split('/')[0];
  const matching = () => chatHistory.filter(t => t.context === context);
  function save() {
    try { (workspaceOwner?sessionStorage:localStorage).setItem(chatStorage, JSON.stringify(chatHistory)); }
    catch { reportFailure('Chat history could not be saved', new Error('Browser storage is full or unavailable.')); }
  }
  function newChat() {
    return {id:crypto.randomUUID(), context, scope, turns:[], draft:''};
  }
  let thread = matching().find(t => t.id === (threadId || activeChats.get(context))) || matching()[0] || newChat();
  function remember(t) {
    if (!chatHistory.includes(t)) chatHistory.unshift(t);
    save();
  }
  let profiles=[];
  apiRequest('/assistant/models').then(rows=>{
    profiles=rows;
    populateModels();
  }).catch(()=>{});
  function populateModels(){
    const select=root.querySelector('[data-model]');
    if(!select || !select.isConnected || root._chatRefresh!==refresh)return;
    select.replaceChildren(...profiles.map(row=>new Option(row.label,row.id)));
    select.value=thread.profile||'default';
    if(!select.value)select.value='default';
    select.hidden=profiles.length<2;
    enhanceSelects(root);
    select.onchange=()=>{thread.profile=select.value;remember(thread);};
  }
  function paint() {
    activeChats.set(context, thread.id);
    root.innerHTML = `<div class="chat-header"><div><h1>${escapeHtml(thread.title || 'Instructor Assistant')}</h1><p>${escapeHtml(thread.scope || (thread.context===context?scope:"Saved conversation"))}</p></div>
    <div class="assistant-scope"><span>Chat scope</span><select id="assistant-scope" data-scope aria-label="Chat scope">${[...scopes].map(([id, label]) =>
      `<option value="${escapeHtml(id)}" ${id === context ? 'selected' : ''}>${escapeHtml(label)}</option>`).join('')}</select></div></div>
    <div class="chat-layout"><aside class="chat-history"><button class="btn" data-new>+ New chat</button><h2>Chat history</h2>
    ${chatHistory.map(t=>`<button class="thread-link" data-thread="${escapeHtml(t.id)}" aria-pressed="${t===thread}">${escapeHtml(t.title || t.turns[0]?.question || t.draft || 'New chat')}</button>`).join('') || '<p class="small muted">Your conversations appear here.</p>'}</aside>
    <div class="chat-main"><div id="chat-log" role="log" aria-live="polite">
    ${thread.turns.map((turn,index)=>`<article class="chat-user"><strong>You</strong><p>${escapeHtml(turn.question)}</p></article>
    <article class="chat-response"><strong>Instructor Assistant</strong><div class="reply-body">${renderReply(turn.answer,escapeHtml)}</div>
    ${turn.edit?`<details><summary>Proposed edit · ${escapeHtml(turn.edit.title)}</summary><p>Shared session for all groups</p><p>Current: ${escapeHtml(turn.edit.original)}</p><p>Proposed: ${escapeHtml(turn.edit.description)}</p><button class="btn" data-preview="${index}">Review in roadmap editor</button></details>`:''}
    ${turn.references?.length?`<details><summary>Sources (${turn.references.length})</summary><ol>${turn.references.map(r=>`<li>${escapeHtml(r.label)}<blockquote>${escapeHtml(r.text)}</blockquote>${r.url ? suggestionSource(r.url,escapeHtml) : ""}</li>`).join('')}</ol></details>`:''}</article>`).join('') ||
    '<div class="chat-empty"><h2>What are you teaching?</h2><button type="button" class="btn" data-prompt>Suggest a coding exercise</button></div>'}
    </div><form><label for="chat-question">Question</label><textarea id="chat-question" name="question" required maxlength="1500" placeholder="Ask your instructor assistant…"></textarea>${courseId?'<label><input type="checkbox" name="publicSources"> Use reviewed public sources for this question</label>':''}<section class="mic-consent" data-consent hidden aria-label="Microphone setup"><strong>Dictate a message</strong><p>Your browser may send audio to its speech service. Review the transcript before sending.</p><button class="btn primary" type="button" data-enable>Start listening</button> <button class="btn" type="button" data-cancel>Cancel</button></section><div class="chat-actions"><span role="status"></span><select id="assistant-model" class="select" data-model aria-label="Assistant model" hidden></select><button type="button" aria-label="Start dictation" title="Start dictation" class="btn mic" data-mic><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v5m-4 0h8"/></svg><span class="sound-wave" aria-hidden="true"><i></i><i></i><i></i><i></i></span></button><button type="submit" class="btn primary">Ask</button></div></form></div></div>`;
    const form=root.querySelector('form'), field=form.elements.question, status=form.querySelector('[role=status]');
    const log=root.querySelector('[role=log]');
    const toggle=root.querySelector('[data-scope]');
    toggle.onchange=()=>mountAssistant(root,courses,escapeHtml,reportFailure,previewEdit,enhanceSelects,toggle.value);
    const busy=pendingChats.has(thread.id);
    if(busy)log.insertAdjacentHTML('beforeend',`<article class="chat-user"><strong>You</strong><p>${escapeHtml(thread.draft)}</p></article>`);
    field.value=busy?'':thread.draft;field.readOnly=busy;
    form.querySelector('[type=submit]').disabled=busy;
    populateModels();
    bindDictation(form,field,status,busy);
    root.querySelector('[data-prompt]')?.addEventListener('click',()=>{field.value='Suggest a coding exercise';field.oninput();field.focus();});
    root.querySelectorAll('[data-preview]').forEach(b=>b.onclick=async()=>{
      if(thread.context!==context){status.textContent='Select the original course and group before reviewing this revision.';return;}
      b.disabled=true;try{await previewEdit(thread.turns[Number(b.dataset.preview)].edit, courseId);}
      catch(error){reportFailure('Could not open session draft',error)}finally{b.disabled=false;}
    });
    if(thread.turns.length){
      const rename=document.createElement('button');rename.className='btn';rename.textContent='Rename chat';
      root.querySelector('.chat-history').append(rename);
      rename.onclick=()=>{
        const row=root.querySelector('[data-thread][aria-pressed="true"]');
        if(!row)return;
        const input=document.createElement('input');
        input.maxLength=72;input.value=thread.title||thread.turns[0].question;
        input.setAttribute('aria-label','Conversation name');row.replaceWith(input);
        input.focus();input.select();rename.disabled=true;
        let done=false;
        function finish(commit){
          if(done)return;done=true;
          if(commit && input.value.trim()){thread.title=input.value.trim();thread.renamed=true;remember(thread);}
          paint();root.querySelector('[data-thread][aria-pressed="true"]')?.focus();
        }
        input.onkeydown=e=>{if(e.key==='Enter'||e.key==='Escape'){e.preventDefault();finish(e.key==='Enter');}};
        input.onblur=()=>finish(true);
      };
    }
    if(busy)showBookWait(status,'Thinking…');
    field.oninput=()=>{thread.draft=field.value;remember(thread);};
    field.onkeydown=e=>{
      if(e.key==='Enter' && !e.shiftKey && !e.isComposing){e.preventDefault();if(!pendingChats.has(thread.id))form.requestSubmit();}
    };
    root.querySelector('[data-new]').onclick=()=>{thread=newChat();paint();root.querySelector('textarea').focus();};
    root.querySelectorAll('[data-thread]').forEach(button=>button.onclick=()=>{
      const saved = chatHistory.find(t=>t.id===button.dataset.thread);
      mountAssistant(root,courses,escapeHtml,reportFailure,previewEdit,enhanceSelects,saved.context,saved.id);
    });
    log.scrollTop=log.scrollHeight;
    form.onsubmit=async event=>{
      event.preventDefault();
      const current=thread, question=field.value.trim();
      if(!question || pendingChats.has(current.id))return;
      const history=current.turns.filter(t=>!t.tool).slice(-6).map(t=>({question:t.question,answer:Array.from(t.answer).slice(0,4000).join('')}));
      current.draft=field.value;remember(current);
      pendingChats.add(current.id);paint();
      try{
        const [savedCourse,savedGroup]=current.context.split('/');
        const started = Date.now();
        const result=await askInstructor(savedCourse==='general'?null:savedCourse,savedGroup||null,question,history,current.memory||"",current.profile||"default",form.elements.publicSources?.checked||false);
        workflowTiming.finish("Assistant response", started);
        if(result.memory)current.memory=result.memory;
        current.turns.push({question,answer:result.answer,references:result.references,edit:result.edit,tool:result.tool});
        if(!current.renamed)current.title=result.title||current.title||question.slice(0,64);
        if(current.draft.trim()===question)current.draft='';
        remember(current);
        if(result.tool)refreshUpdateQueue(savedCourse).catch(error=>reportFailure('Could not refresh Approvals',error));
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
  const refresh=event=>{if(thread.id===event.detail){paint();
    if(!thread.draft && !matchMedia('(prefers-reduced-motion: reduce)').matches){
      const body=root.querySelector('#chat-log article:last-child .reply-body');
      if(body){
        const text=thread.turns.at(-1).answer, html=body.innerHTML;let end=0;
        const reveal=()=>{if(!body.isConnected)return;end+=Math.max(8,Math.ceil(text.length/40));
          if(end>=text.length){body.innerHTML=html;return}body.textContent=text.slice(0,end);requestAnimationFrame(reveal);};
        reveal();
      }
    }
    root.querySelector('textarea').focus();}};
  root._chatRefresh=refresh;
  paint();
}
window.addEventListener('teachflow-chat-update',event=>document.querySelector('#assistant-workspace')?._chatRefresh?.(event));

function renderReply(text,escapeHtml){
  return text.split(/`{3}/).map((part,i)=>i%2
    ? `<pre><code>${escapeHtml(part.replace(/^[\w+-]*\n/,''))}</code></pre>`
    : `<p>${escapeHtml(part)}</p>`).join('');
}

function bindDictation(form,field,status,busy){
  const button=form.querySelector('[data-mic]');
  button.disabled=busy;
  const panel=form.querySelector('[data-consent]');
  let recognition, wanted=false, timer, observer, emptyEnds=0;

  function listening(active){
    button.setAttribute('aria-pressed',String(active));
    button.title=active?'Stop dictation':'Start dictation';
    button.setAttribute('aria-label',button.title);
  }
  function finish(message){
    wanted=false;
    clearTimeout(timer);
    observer?.disconnect();
    listening(false);
    status.textContent=message;
  }
  function start(){
    if(!wanted || !form.isConnected)return;
    const Speech=window.SpeechRecognition || window.webkitSpeechRecognition;
    const session=new Speech();
    recognition=session;
    session.lang=navigator.language;
    session.continuous=true;
    session.interimResults=true;
    let heard=false;
    session.onstart=()=>{if(wanted)status.textContent='Listening…';};
    session.onresult=e=>{
      if(!form.isConnected)return;
      let interim='';
      for(let i=e.resultIndex;i<e.results.length;i++){
        const text=e.results[i][0].transcript;
        if(text.trim())heard=true;
        if(e.results[i].isFinal){
          field.value=(field.value+' '+text).trim().slice(0,field.maxLength);
          field.oninput();
        }else interim+=text;
      }
      if(wanted)status.textContent=interim || 'Listening…';
    };
    session.onerror=e=>{
      if(e.error!=='no-speech')finish('Dictation stopped ('+e.error+'). Check microphone access or type your message.');
    };
    session.onend=()=>{
      recognition=null;
      if(!wanted || !form.isConnected)return;
      emptyEnds=heard?0:emptyEnds+1;
      if(emptyEnds>=3){finish('No speech detected. Check your microphone and try again.');return;}
      status.textContent='Reconnecting microphone…';
      timer=setTimeout(start,250);
    };
    try{session.start();}catch{recognition=null;finish('Could not start the microphone. Check browser permissions and try again.');}
  }
  function begin(){
    panel.hidden=true;
    wanted=true;emptyEnds=0;listening(true);
    status.textContent='Starting microphone…';
    observer=new MutationObserver(()=>{
      if(!form.isConnected){finish('');recognition?.abort();}
    });
    observer.observe(document.body,{childList:true,subtree:true});
    start();
  }
  panel.querySelector('[data-enable]').onclick=()=>{
    sessionStorage.setItem('teachflow.mic','yes');
    button.focus();begin();
  };
  function closePanel(){panel.hidden=true;button.focus();}
  panel.querySelector('[data-cancel]').onclick=closePanel;
  panel.onkeydown=e=>{if(e.key==='Escape')closePanel();};
  button.onclick=()=>{
    if(wanted){finish('Review your transcript before sending.');recognition?.stop();return;}
    if(recognition)return;
    if(!(window.SpeechRecognition || window.webkitSpeechRecognition)){
      status.textContent='Browser dictation is unavailable. On Windows, focus the message box and press Windows + H.';
      field.focus();return;
    }
    if(sessionStorage.getItem('teachflow.mic'))begin();
    else{panel.hidden=false;panel.querySelector('[data-enable]').focus();}
  };
}
