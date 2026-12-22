/* Display preferences affect only this browser; queue priority remains in SQLite. */
const taskStates=['queued','active','paused','blocked','completed','failed','cancelled'];
const managerRender=render;render=()=>{managerRender();$('task-title').value=config.title||''};
const managerSync=sync;sync=()=>{managerSync();const title=$('task-title').value.trim();if(title)config.title=title;else delete config.title};
$('task-title').onchange=sync;
const preferenceKey='oversee.task-manager.v1';
let taskPreferences={search:'',status:'',sort:'created_at',direction:'desc',collapsed:['completed','cancelled']};
try{const saved=JSON.parse(localStorage.getItem(preferenceKey));if(saved&&typeof saved==='object')taskPreferences={...taskPreferences,...saved}}catch{}
if(!['created_at','updated_at','started_at','completed_at'].includes(taskPreferences.sort))taskPreferences.sort='created_at';
if(!['asc','desc'].includes(taskPreferences.direction))taskPreferences.direction='desc';
if(!Array.isArray(taskPreferences.collapsed))taskPreferences.collapsed=[];
let taskRows=[],selectedTask=null;
const savePreferences=()=>localStorage.setItem(preferenceKey,JSON.stringify(taskPreferences));
const node=(tag,value)=>{const el=document.createElement(tag);el.textContent=value??'';return el};
function utcDate(raw){const iso=raw.includes('T')?raw:raw.replace(' ','T');return new Date(/(?:Z|[+-]\d\d:?\d\d)$/.test(iso)?iso:iso+'Z')}
function localStamp(raw){if(!raw)return '—';const date=utcDate(raw);return Number.isNaN(date.valueOf())?raw:new Intl.DateTimeFormat(undefined,{dateStyle:'medium',timeStyle:'medium'}).format(date)}
function stampNumber(raw){if(!raw)return -Infinity;const value=utcDate(raw).valueOf();return Number.isNaN(value)?-Infinity:value}
function sortedTasks(rows){const sign=taskPreferences.direction==='asc'?1:-1;return [...rows].sort((a,b)=>{const difference=stampNumber(a[taskPreferences.sort])-stampNumber(b[taskPreferences.sort]);return difference?sign*difference:a.id.localeCompare(b.id)})}
function taskTitle(entry){return typeof entry.config.title==='string'&&entry.config.title.trim()?entry.config.title:entry.task_id}
function taskButton(label,action){const button=node('button',label);button.type='button';button.onclick=action;return button}
async function queueAction(entry,action,body){if(action==='cancel'&&!confirm(`Cancel ${entry.task_id}?`))return;await api(`/api/queue/${encodeURIComponent(entry.id)}/${action}`,'POST',body);await refreshTasks();if(selectedTask===entry.id)await inspectTask()}
function renderTasks(){const host=$('task-groups');host.replaceChildren();const query=taskPreferences.search.toLocaleLowerCase();const matching=taskRows.filter(e=>(!taskPreferences.status||e.state===taskPreferences.status)&&(!query||e.task_id.toLocaleLowerCase().includes(query)||taskTitle(e).toLocaleLowerCase().includes(query)));
 const waiting=taskRows.filter(e=>e.run_id===null&&['queued','paused'].includes(e.state)).sort((a,b)=>a.position-b.position||a.id.localeCompare(b.id));
 for(const state of taskStates){const rows=sortedTasks(matching.filter(e=>e.state===state));if(!rows.length)continue;const group=document.createElement('details');group.open=!taskPreferences.collapsed.includes(state);group.ontoggle=()=>{const set=new Set(taskPreferences.collapsed);group.open?set.delete(state):set.add(state);taskPreferences.collapsed=[...set];savePreferences()};group.append(node('summary',`${state} (${rows.length})`));
  for(const entry of rows){const item=document.createElement('article');item.className='task-row';const title=taskButton(`${entry.task_id} · ${taskTitle(entry)}`,()=>{selectedTask=entry.id;inspectTask().catch(e=>msg(e.message))});item.append(title);const meta=node('div',`Status ${entry.state} · Stage ${entry.current_stage||'—'} · Progress ${entry.completed_count}/${entry.stage_count} · Queue ${waiting.findIndex(x=>x.id===entry.id)+1||'—'}`);item.append(meta,node('div',`Created ${localStamp(entry.created_at)} · Updated ${localStamp(entry.updated_at)} · Started ${localStamp(entry.started_at)} · Completed ${localStamp(entry.completed_at)}`));if(entry.error)item.append(node('div',`Reason: ${entry.error}`));const controls=document.createElement('div');controls.className='row';
   if(entry.state==='queued')controls.append(taskButton('Claim (create run)',()=>queueAction(entry,'claim').catch(e=>msg(e.message))));
   if(['queued','active'].includes(entry.state))controls.append(taskButton('Pause',()=>queueAction(entry,'pause').catch(e=>msg(e.message))));
   if(entry.state==='paused'||entry.state==='blocked')controls.append(taskButton('Resume',()=>queueAction(entry,'resume').catch(e=>msg(e.message))));
   if(['queued','paused'].includes(entry.state)&&!entry.run_id){const index=waiting.findIndex(x=>x.id===entry.id);if(index>0)controls.append(taskButton('Move up',()=>queueAction(entry,'reorder',{before_id:waiting[index-1].id}).catch(e=>msg(e.message))));if(index>=0&&index<waiting.length-1)controls.append(taskButton('Move down',()=>queueAction(entry,'reorder',{before_id:waiting[index+2]?.id||null}).catch(e=>msg(e.message))));}
   if(['queued','active','paused','blocked'].includes(entry.state))controls.append(taskButton('Cancel',()=>queueAction(entry,'cancel').catch(e=>msg(e.message))));item.append(controls);group.append(item)}host.append(group)}
 if(!host.children.length)host.append(node('p','No matching tasks.'))}
async function refreshTasks(){taskRows=(await api('/api/queue')).entries;renderTasks()}
async function inspectTask(){const entry=await api('/api/queue/'+encodeURIComponent(selectedTask));const host=$('task-detail');host.replaceChildren();host.append(node('p',`${entry.task_id} · ${taskTitle(entry)} · ${entry.state}`),node('p',`Queue entry ${entry.id} · Run ${entry.run_id||'not claimed'} · Stage ${entry.execution?.run.current_stage||'—'}`));
 if(entry.error)host.append(node('p',`Reason: ${entry.error}`));if(!entry.execution)return;const execution=entry.execution;host.append(node('p',`Run state: ${execution.run.state} · Rework cycles: ${execution.run.rework_cycles}`));
 const stages=document.createElement('ol');for(const stage of execution.stages){const item=node('li',`${stage.stage_id}: ${stage.state} · attempt ${stage.attempt_id||'—'} · send ${stage.send_outcome||'—'}`);if(stage.result){try{const result=JSON.parse(stage.result);item.append(node('div',`Verification: ${(result.verification||[]).map(v=>`${v.name} ${v.status}`).join(', ')||'—'}`),node('div',`Evidence and reports: ${(result.evidence_refs||[]).join(' · ')||'—'}`))}catch{item.append(node('div','Stored result could not be parsed'))}}stages.append(item)}host.append(stages);
 const history=document.createElement('details');history.append(node('summary',`Execution history (${execution.stage_history.length} attempts)`));const pre=node('pre',JSON.stringify(execution.stage_history,null,2));history.append(pre);host.append(history);
 host.append(taskButton('Open run details',()=>{selected=entry.run_id;inspect().catch(e=>msg(e.message));$('run-title').scrollIntoView()}))}
for(const [id,key] of [['task-search','search'],['task-status','status'],['task-sort','sort'],['task-direction','direction']]){$(id).value=taskPreferences[key];$(id).oninput=()=>{taskPreferences[key]=$(id).value;savePreferences();renderTasks()}}
for(const state of taskStates)$('task-status').add(new Option(state,state));$('task-status').value=taskPreferences.status;
for(const [id,collapsed] of [['collapse-done',true],['expand-done',false]])$(id).onclick=()=>{const set=new Set(taskPreferences.collapsed);for(const state of ['completed','cancelled'])collapsed?set.add(state):set.delete(state);taskPreferences.collapsed=[...set];savePreferences();renderTasks()};
$('enqueue-current').onclick=()=>guarded(async()=>{const validated=(await api('/api/validate','POST',config)).config;await api('/api/queue','POST',validated);await refreshTasks()});
$('batch-import').onclick=()=>$('batch-file').click();$('batch-file').onchange=async event=>{try{const file=event.target.files[0];if(!file)return;const body=JSON.parse(await file.text());const result=await api('/api/queue/batch','POST',body);msg(`Enqueued ${result.entries.length} tasks`);await refreshTasks()}catch(error){msg(error.message)}finally{event.target.value=''}};
const deletePreset=taskButton('Delete selected preset',async()=>{try{const name=$('templates').value;if(!name)throw Error('Select a preset');if(!confirm(`Delete preset ${name}?`))return;await api('/api/templates/'+encodeURIComponent(name),'DELETE');await templates();msg(`Deleted preset ${name}`)}catch(error){msg(error.message)}});$('templates').parentElement.append(deletePreset);
refreshTasks().catch(e=>msg(e.message));setInterval(()=>refreshTasks().catch(e=>msg(e.message)),5000);
