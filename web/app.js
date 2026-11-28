const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const titles={search:'Поиск',history:'История поисков',pending:'Ожидают ответа',answered:'Одобрение ответов',faq:'База знаний',documents:'Документация',users:'Управление',stats:'Статистика',audit:'Журнал',profile:'Мой профиль',ignore:'Игнор-лист'};
const menus={employee:['search','history','profile'],support:['pending','answered','faq','documents','profile'],admin:['users','ignore','stats','audit','profile']};
const states={info:'Справка сервиса',off_topic:'Чат по регламентам',answered:'Ответ по источнику',clarify:'Нужно уточнение',reviewed:'Подтверждено',pending:'В службе качества'};
const roles={employee:'Сотрудник',support:'Служба качества',admin:'Администратор'};
let user, page, ticket, docs=[], activeDoc, faqs=[], users=[];
const view=html=>{$('#view').innerHTML=html;updateControls()};
const btn=(title,act,id='',style='')=>`<button type="button" class="${style}" data-act="${act}" data-id="${esc(id)}">${esc(title)}</button>`;
const input=(label,name,value='',type='text')=>`<label>${label}<input required type="${type}" name="${name}" value="${esc(value)}"></label>`;
const area=(label,name,value='')=>`<label>${label}<textarea required name="${name}">${esc(value)}</textarea></label>`;
const form=(name,html,button)=>`<form data-form="${name}" class="panel">${html}<button class="primary">${button}</button></form>`;
const option=(id,label)=>`<option value="${esc(id)}">${esc(label)}</option>`;
const date=t=>new Date(1000*t).toLocaleString('ru');
const modal=html=>{$('dialog article').innerHTML=html;if(!$('#modal').open)$('#modal').showModal()};
$('#close').onclick=()=>$('#modal').close();
async function api(path,method='GET',data){
 const resp=await fetch('/api/'+path,{method,headers:{'Content-Type':'application/json',Authorization:'Bearer '+(sessionStorage.token||'')},body:data?JSON.stringify(data):undefined});
 const val=await resp.json(); if(!resp.ok){if(resp.status===401&&path!=='login')guest();throw Object.assign(Error(val.error),{status:resp.status})}return val;
}
function guest(){activeSearch=null;finishedSearch=null;ticket=null;$('#search-status').hidden=true;$('#modal').close();user=null;sessionStorage.removeItem('token');document.body.className='guest';view('<div class="login"><h1>Вход в систему</h1>'+form('login',input('Логин','login')+input('Пароль','password','','password'),'Войти')+'</div>')}
async function home(){user=await api('me');document.body.className='';$('#role').textContent=roles[user.role];$('#account').innerHTML=esc(user.login)+' '+btn('Выйти','logout');await go(menus[user.role][0]);await deepLink();restoreSearch()}
function evidence(m){
 const sources=m.sources||(m.source?[m.source]:[]);
 const table=m.table?'<div class="table-scroll"><table><thead><tr>'+m.table.columns.map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr></thead><tbody>'+
  m.table.rows.map(row=>'<tr>'+row.map(c=>'<td>'+esc(c)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>':'';
 const snippets=sources.map((source,i)=>'<blockquote class="evidence"><small>['+(i+1)+'] '+esc(source.name)+' · '+esc(source.ref)+'</small><div>'+
  esc(source.excerpt||source.quote)+'</div>'+btn('Открыть пункт','source',source.id)+'</blockquote>').join('');
 return table+(sources.length>4?'<details><summary>Источники ('+sources.length+')</summary>'+snippets+'</details>':snippets);
}
function chat(t){
 ticket=t;
 const log=t.messages.map(m=>`<div class="msg ${esc(m.role)}"><small>${esc(({agent:'Агент',support:'Служба качества',user:'Сотрудник'})[m.role])} · ${date(m.time)}</small><p>${esc(m.text)}</p>${evidence(m)} ${m.level?'<span class="badge">'+esc(m.level)+'</span>':''}</div>`).join('');
 let controls='';
 if(user.role==='employee'){
  controls=t.choices.length>8?input('Найти вариант','choiceFilter')+'<div id="choice-results"></div>':choiceButtons(t.choices);
  if(t.id)controls+=form('reply',area(['answered','reviewed'].includes(t.state)?'Задать следующий вопрос':'Ваше уточнение','text'),'Отправить');
  if(['answered','reviewed'].includes(t.state))controls+=btn(t.rating==='yes'?'✓ Помогло':'Помогло','helpful')+' ';
  if(!t.id)controls+=form('ask',area('Вопрос по регламенту','question')+documentPicker(),'Спросить');
  if(t.id&&t.state!=='pending')controls+=btn('Написать в службу качества','support');
 }else if(['answered','pending'].includes(t.state))controls=btn('Подготовить подтверждённый ответ','review','','primary');
 view(`${t.id?'<small>Обращение № '+esc(t.id.slice(0,8))+'</small>':''}<h1>${esc(states[t.state])}</h1>${log}${t.notice?'<p role="status">'+esc(t.notice)+'</p>':''}${controls}`);
 if($('#choice-results'))filterChoices('');
}
async function go(next){
 page=next;ticket=null;$('#alert').textContent='';
 $('#nav').innerHTML=menus[user.role].map(p=>btn(titles[p],'page',p,page===p?'active':'')).join('');
 const title='<h1>'+titles[page]+'</h1>';
 if(page==='profile'){
  return view(title+'<section class="card"><h2>'+esc(user.login)+'</h2><p>'+roles[user.role]+'</p><div class="actions">'+
   menus[user.role].filter(p=>p!=='profile').map(p=>btn(titles[p],'page',p)).join(' ')+'</div></section>');
 }
 if(page==='ignore'){
  const list=await api('ignore-words');
  return view(title+'<p>Эти слова пропускаются при поиске по тегам. Исходный вопрос остаётся в истории.</p>'+
   form('ignore',input('Добавить слово','word'),'Добавить')+
   '<div class="actions">'+list.words.map(w=>btn('Удалить «'+w+'»','removeIgnore',w)).join(' ')+'</div>');
 }
 if(page==='search')return view(title+'<p class="muted">'+(user.answer_model?'Модель для анализа: '+esc(user.answer_model):'Автономный поиск по регламентам')+'</p>'+form('ask',area('Вопрос по регламенту','question')+documentPicker(),'Найти ответ'));
 if(['pending','answered','history'].includes(page)){
  const list=(await api('tickets')).filter(t=>page==='history'||t.state===page);
  return view(title+(list.map(t=>`<button class="row" data-act="ticket" data-id="${t.id}">${esc(t.question)}<small>${date(t.updated)} · ${states[t.state]}</small></button>`).join('')||'<p>Обращений пока нет.</p>'))}
 if(page==='documents'){
  view(title+btn('Добавить документ','upload','','primary')+input('Найти документ по названию или тегу','docFilter')+'<div id="document-results" aria-live="polite"></div>');
  return listDocuments(0)}
 if(page==='faq'){faqs=await api('faq');view(title+btn('Добавить ответ','editFaq','','primary')+input('Поиск по базе','filter')+'<div id="results"></div>');return filterFaq('')}
 if(page==='users'){users=await api('users');return view(title+btn('Добавить сотрудника','addUser','','primary')+users.map(u=>`<section class="card"><b>${esc(u.login)}</b> · ${roles[u.role]} · ${u.active?'Активна':'Отключена'} ${u.role!=='admin'?btn('Изменить','editUser',u.id):''}</section>`).join(''))}
 if(page==='stats'){const data=await api('stats');return view(title+'<div class="grid">'+Object.entries({users:'Пользователи',docs:'Документы',parts:'Фрагменты',tickets:'Обращения',faq:'Подтверждённые ответы',requests_hour:'Запросы за час'}).map(([k,v])=>`<div class="card"><b class="metric">${data[k]}</b>${v}</div>`).join('')+'</div>'+data.states.map(s=>'<p>'+esc(states[s.state])+' · '+s.n+'</p>').join(''))}
 if(page==='audit')view(title+(await api('audit')).map(a=>`<div class="card">${date(a.ts)} · ${esc(a.action)}<small> · ${esc(a.uid)} → ${esc(a.target)}</small></div>`).join(''));
}
function filterFaq(q){$('#results').innerHTML=faqs.filter(f=>([f.question,...f.aliases,f.answer].join(' ')).toLowerCase().includes(q.toLowerCase())).map(f=>`<section class="card"><h2>${esc(f.question)}</h2><p>${esc(f.answer)}</p>${f.aliases.length?'<details><summary>Другие формулировки ('+f.aliases.length+')</summary><ul>'+f.aliases.map(q=>'<li>'+esc(q)+'</li>').join('')+'</ul></details>':''}<small>${esc(f.name)} · ${esc(f.ref)} · ${esc(f.quality)}</small><div>${btn('Изменить','editFaq',f.id)} ${btn('Удалить','delFaq',f.id)}</div></section>`).join('')||'<p>Записей нет.</p>'}
const docFields=m=>['type','topic','kind','ocr'].map((k,i)=>`<label>${['Тип документации','Тема','Вид документа','Распознавание'][i]}<input name="${k}" value="${esc(m[k])}"></label>`).join('');
async function editor(f,review){
 const related=review?await api('tickets/'+ticket.id+'/similar'):[];
 const variants='<label>Другие формулировки вопроса (по одной на строку)<textarea name="aliases">'+esc((f.aliases||[]).join('\n'))+'</textarea></label>';
 const group=related.length?'<fieldset><legend>Похожие обращения</legend><p>Отметьте вопросы, для которых подходят этот ответ и источник.</p>'+related.map(t=>'<label class="related"><input type="checkbox" name="related" value="'+esc(t.id)+'">'+esc(t.question)+'</label>').join('')+'</fieldset>':'';
 modal(form(review?'approve':'faq',input('Полный вопрос с уточнениями','question',f.question)+variants+group+area('Проверенный ответ','answer',f.answer)+documentPicker(f.doc,f.name,true)+'<label>Пункт<select name="part" required></select></label><p id="excerpt" class="quote"></p>'+(!review?input('Оценка качества','quality',f.quality||'Подтверждено службой качества'):'')+`<input type="hidden" name="id" value="${esc(f.id||'')}">`,'Сохранить в базе знаний'));
 if(f.doc)await loadParts(f.doc,f.part);
}
async function loadParts(id,part){
 const select=$('dialog [name=part]');
 select.innerHTML='';
 $('#excerpt').textContent='';
 const doc=await api('documents/'+id);
 if(!select.isConnected||$('dialog [name=doc]').value!==id)return;
 activeDoc=doc;
 select.innerHTML=doc.parts.map(p=>option(p.id,p.ref+' '+p.quote.slice(0,65))).join('');
 if(part)select.value=part;
 excerpt();
}
function excerpt(){$('#excerpt').textContent=activeDoc.parts.find(x=>x.id===$('[name=part]').value)?.quote||''}
async function action(act,id){
 if(act==='cancelSearch')return cancelSearch();
 if(act==='openResult'){const result=finishedSearch;finishedSearch=null;await go('search');chat(result);$('#search-status').hidden=true;return}
 if(act==='docPage')return listDocuments(Number(id));
 if(act==='removeIgnore'){await api('ignore-words','DELETE',{word:id});return go('ignore')}
 if(act==='logout'){await api('logout','POST');return guest()}
 if(act==='page')return go(id);
 if(act==='ticket')return chat(await api('tickets/'+id));
 if(act==='source'){const snap=ticket.messages.flatMap(m=>m.sources||(m.source?[m.source]:[])).find(s=>s.id===id);return modal('<h2>'+esc(snap.name)+'</h2><small>'+esc(snap.ref)+' · Цитата на момент ответа</small><p class="quote">'+esc(snap.quote)+'</p><a href="#source/'+encodeURIComponent(id)+'">Открыть действующий пункт</a>')}
 if(act==='choice')return beginSearch({ticket:ticket.id,choice:id});
 if(['support','helpful'].includes(act))return chat(await api('tickets/'+ticket.id,'POST',{action:act}));
 if(act==='review'){const m=ticket.messages.findLast(x=>x.source)||{};return editor({question:ticket.messages.filter(x=>x.role==='user').map(x=>x.text).join(' — '),answer:m.text,doc:m.source?.doc,name:m.source?.name,part:m.source?.id},true)}
 if(act==='editFaq')return editor(faqs.find(f=>f.id===id)||{},false);
 if(act==='doc'){activeDoc=await api('documents/'+id);return modal('<h2>'+esc(activeDoc.name)+'</h2>'+activeDoc.parts.map(p=>`<details><summary>${esc(p.ref+' '+p.quote.slice(0,60))}</summary><p class="quote">${esc(p.quote)}</p>${form('tags',input('Теги фрагмента','part_tags',p.tags)+'<input type="hidden" name="part" value="'+p.id+'">','Обновить теги')}</details>`).join(''))}
 if(act==='upload'||act==='replace')return modal(form('upload','<label>Файл<input type="file" name="file" accept=".pdf,.docx,.txt,.png,.jpg,.jpeg" required></label><input type="hidden" name="id" value="'+esc(id)+'">'+(id?'<p>Замена обновит индекс и снимет с публикации ответы из старой версии.</p>':docFields({})),'Индексировать'));
 if(act==='meta'){const d=docs.find(x=>x.id===id);return modal(form('meta',docFields(JSON.parse(d.meta))+input('Теги','tags',d.tags)+area('Аннотация','summary',d.summary)+'<input type="hidden" name="id" value="'+id+'">','Сохранить'))}
 if(act==='delDoc'||act==='delFaq'){if(confirm(act==='delDoc'?'Удалить документ и его подтверждённые ответы?':'Удалить ответ?')){await api((act==='delDoc'?'documents/':'faq/')+id,'DELETE');return go(page)}}
 if(act==='addUser'||act==='editUser'){const u=users.find(x=>x.id===id);modal(form('account',(u?'':input('Логин','login')+input('Пароль от 10 символов','password','','password'))+'<label>Роль<select name="role">'+option('employee','Сотрудник')+option('support','Служба качества')+'</select></label>'+(u?'<label>Состояние<select name="active">'+option('1','Активна')+option('0','Отключена')+'</select></label>':'')+'<input type="hidden" name="id" value="'+id+'">','Сохранить'));if(u){$('[name=role]').value=u.role;$('[name=active]').value=u.active}}
}
function report(e){if($('#modal').open){let el=$('#modal [role=alert]');if(!el){el=document.createElement('p');el.setAttribute('role','alert');$('dialog article').prepend(el)}el.textContent=e.message}else $('#alert').textContent=e.message}
document.addEventListener('click',e=>{const b=e.target.closest('[data-act]');if(b){b.disabled=true;action(b.dataset.act,b.dataset.id).catch(report).finally(()=>b.disabled=false)}});
document.addEventListener('input',e=>{if(e.target.name==='filter')filterFaq(e.target.value)});
document.addEventListener('change',e=>{if(e.target.name==='part')excerpt()});
async function submit(name,d){
 if(name==='ignore'){await api('ignore-words','POST',{word:d.word});return go('ignore')}
 if(name==='login'){const s=await api('login','POST',d);sessionStorage.token=s.token;return home()}
 if(name==='ask')return beginSearch({question:d.question,doc:d.doc||undefined});
 if(name==='reply')return beginSearch({ticket:ticket.id,text:d.text});
 if(name==='approve'||name==='faq')d.aliases=d.aliases.split('\n').map(q=>q.trim()).filter(Boolean);
 if(name==='approve'){const t=await api('tickets/'+ticket.id,'POST',{action:'approve',...d});$('#modal').close();return chat(t)}
 const suffix=d.id?'/'+d.id:'';
 if(name==='faq')await api('faq'+suffix,d.id?'PATCH':'POST',d);
 if(name==='account')await api('users'+suffix,d.id?'PATCH':'POST',{...d,active:d.active==='1'});
 if(name==='tags')await api('documents/'+activeDoc.id,'PATCH',d);
 const meta={type:d.type,topic:d.topic,kind:d.kind,ocr:d.ocr};
 if(name==='meta')await api('documents'+suffix,'PATCH',{...d,meta});
 if(name==='upload'){if(d.file.size>8388608)throw Error('Максимальный размер файла — 8 МБ.');const file=await new Promise((ok,fail)=>{const r=new FileReader();r.onload=()=>ok(r.result.split(',')[1]);r.onerror=fail;r.readAsDataURL(d.file)});await api('documents'+suffix,d.id?'PUT':'POST',{name:d.file.name,file,meta})}
 $('#modal').close();await go(page);
}
document.addEventListener('submit',e=>{e.preventDefault();const b=e.submitter||e.target.querySelector('button.primary');b.disabled=true;submit(e.target.dataset.form,formData(e.target)).catch(report).finally(()=>b.disabled=false)});


async function deepLink(){
 const m=location.hash.match(/^#source\/([a-f0-9]{32})$/);
 if(user && m){const p=await api('parts/'+m[1]);modal('<h2>'+esc(p.name)+'</h2><small>'+esc(p.ref)+'</small><p class="quote">'+esc(p.quote)+'</p>')}
}
window.addEventListener('hashchange',()=>deepLink().catch(report));
// Keep the employee's open chat in sync after a specialist replies.
setInterval(async ()=>{
 const current=ticket;
 if(activeSearch||document.hidden||user?.role!=='employee'||current?.state!=='pending'||$('#modal').open)return;
 try{
  const latest=await api('tickets/'+current.id);
  if(ticket===current && (latest.state!==current.state||latest.messages.length!==current.messages.length))chat(latest);
 }catch(e){report(e)}
},10000);

function formData(el){
 const data=new FormData(el), result=Object.fromEntries(data);
 if(el.dataset.form==='approve')result.related=data.getAll('related');
 return result;
}

const choiceButtons=choices=>choices.map(c=>btn(c.label,'choice',c.id)).join(' ');
function filterChoices(q){
 const matches=ticket.choices.filter(c=>fold(c.label).includes(fold(q)));
 $('#choice-results').innerHTML=choiceButtons(matches.slice(0,8))+(matches.length>8?'<p>Уточните название, чтобы увидеть другие варианты.</p>':matches.length?'':'<p>Совпадений нет.</p>');
}
const fold=s=>s.toLocaleLowerCase('ru').replaceAll('ё','е');

let docListVersion=0;
async function listDocuments(offset){
 const version=++docListVersion;
 const query=$('[name=docFilter]').value;
 const result=await api('documents?q='+encodeURIComponent(query)+'&offset='+offset);
 if(version!==docListVersion||page!=='documents'||$('[name=docFilter]').value!==query)return;
 docs=result.items;
 $('#document-results').innerHTML=docs.map(d=>`<section class="card"><h2>${esc(d.name)}</h2><span class="badge">${d.status==='indexed'?'В поиске':'Ожидает OCR'}</span><p>${esc(d.summary)}</p><small>${esc(d.tags)}</small><div class="actions">${btn('Открыть','doc',d.id)} ${btn('Изменить','meta',d.id)} ${btn('Заменить файл','replace',d.id)} ${btn('Удалить','delDoc',d.id)}</div></section>`).join('')||'<p>Документы не найдены.</p>';
 $('#document-results').innerHTML+='<div class="actions">'+(offset?btn('Назад','docPage',Math.max(0,offset-8)):'')+(result.more?btn('Дальше','docPage',offset+8):'')+'</div>';
}
function documentPicker(id='',name='',required=false){
 return `<div class="picker"><label>${required?'Документ-источник':'Искать в документе (необязательно)'}<input type="search" name="docName" autocomplete="off" maxlength="240" placeholder="Введите название" value="${esc(name)}" ${required?'required':''}></label><input type="hidden" name="doc" value="${esc(id)}"><div class="suggestions"></div></div>`;
}
async function suggest(input){
 const query=input.value, picker=input.closest('.picker');
 const {items,more}=await api('catalog?q='+encodeURIComponent(query));
 if(!input.isConnected||input.value!==query||document.activeElement!==input)return;
 picker.querySelector('.suggestions').innerHTML=items.map(d=>`<button type="button" data-document="${esc(d.id)}">${esc(d.name)}</button>`).join('')+
  (more?'<small>Уточните название для поиска других документов.</small>':items.length?'':'<small>Документы не найдены.</small>');
}
document.addEventListener('click',e=>{
 const b=e.target.closest('[data-document]');
 if(!b)return;
 const picker=b.closest('.picker'), input=picker.querySelector('[name=docName]');
 input.value=b.textContent;input.setCustomValidity('');
 picker.querySelector('[name=doc]').value=b.dataset.document;
 picker.querySelector('.suggestions').replaceChildren();
 if(picker.closest('dialog'))loadParts(b.dataset.document).catch(report);
});
document.addEventListener('focusin',e=>{if(e.target.name==='docName')suggest(e.target).catch(report)});
document.addEventListener('focusout',e=>{
 const picker=e.target.closest('.picker');
 if(picker&&!picker.contains(e.relatedTarget))picker.querySelector('.suggestions').replaceChildren();
});
let filterTimer;
document.addEventListener('input',e=>{
 const el=e.target;
 if(el.name==='choiceFilter')filterChoices(el.value);
 if(el.name==='docName'){
  el.closest('.picker').querySelector('[name=doc]').value='';
  el.closest('.picker').querySelector('.suggestions').replaceChildren();
  el.setCustomValidity(el.value?'Выберите документ из подсказок.':'');
  if(el.closest('dialog')){$('dialog [name=part]').replaceChildren();$('#excerpt').textContent=''}
 }
 if(el.name==='docName'||el.name==='docFilter'){
  clearTimeout(filterTimer);
  filterTimer=setTimeout(()=>{if(el.isConnected)(el.name==='docName'?suggest(el):listDocuments(0)).catch(report)},180);
 }
});

let activeSearch=null,finishedSearch=null;
function jobStatus(label,controls='',busy=false){
 $('#search-status').hidden=false;
 $('#job-label').textContent=label;
 $('#job-progress').hidden=!busy;
 $('#job-actions').innerHTML=controls;
}
function updateControls(){
 document.querySelectorAll('[data-form=ask] button.primary,[data-form=reply] button.primary,[data-act=choice],[data-act=support],[data-act=helpful]').forEach(b=>b.disabled=!!activeSearch);
}
function restoreSearch(){
 const saved=sessionStorage.getItem('search.'+user.id);
 if(saved&&!activeSearch)trackSearch(JSON.parse(saved));
}
function beginSearch(data){
 if(activeSearch)return;
 const bytes=crypto.getRandomValues(new Uint8Array(16));
 const id=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
 return trackSearch({data:{...data,request_id:id},owner:user.id,page,ticket:ticket?.id,accepted:false});
}
function keepSearch(job){sessionStorage.setItem('search.'+job.owner,JSON.stringify(job))}
async function trackSearch(job){
 activeSearch=job;finishedSearch=null;keepSearch(job);
 updateControls();
 const cancelButton=()=>job.cancelling?'':btn('Отменить поиск','cancelSearch');
 jobStatus(job.cancelling?'Отменяем поиск…':'Отправляем запрос…',cancelButton(),true);
 while(activeSearch===job){
  try{
   let state;
   if(!job.accepted){
    state=await api('searches','POST',job.data);
    if(activeSearch!==job)return;
    job.accepted=true;keepSearch(job);
   }else{
    state=await api('searches/'+job.data.request_id,job.cancelling?'DELETE':'GET');
   }
   if(activeSearch!==job)return;
   if(['done','failed','cancelled'].includes(state.state)){
    activeSearch=null;sessionStorage.removeItem('search.'+job.owner);
    updateControls();
    if(state.state==='done'){
     if(page===job.page&&(ticket?.id===job.ticket||page==='search'&&!ticket)){
      $('#search-status').hidden=true;chat(state.ticket);
     }else{
      finishedSearch=state.ticket;jobStatus('Поиск завершён.',btn('Открыть результат','openResult'));
     }
    }else jobStatus(state.error||'Поиск отменён.');
    return;
   }
   jobStatus(job.cancelling?'Отменяем поиск…':state.state==='queued'?(state.position?'В очереди · место '+state.position:'Запрос принят…'):'Ищем ответ в документах…',cancelButton(),true);
  }catch(e){
   if(activeSearch!==job)return;
   if(e.status&&e.status<500){
    activeSearch=null;sessionStorage.removeItem('search.'+job.owner);updateControls();jobStatus(e.message);return;
   }
   jobStatus('Связь с сервером прервана. Повторяем запрос…',cancelButton(),true);
  }
  await new Promise(resolve=>{jobWake=resolve;setTimeout(resolve,650)});
 }
}
let jobWake;
function cancelSearch(){
 if(!activeSearch)return;
 activeSearch.cancelling=true;keepSearch(activeSearch);
 jobStatus('Отменяем поиск…','',true);
 jobWake?.();
}
if(sessionStorage.token)home().catch(report);else guest();
