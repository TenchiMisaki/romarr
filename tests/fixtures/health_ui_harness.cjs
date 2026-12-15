/* Run the real Health renderer against a minimal DOM and controlled API. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.resolve(__dirname, '../../romarr/ui.py'), 'utf8');
const start = source.indexOf('RENDER.health=async()=>{');
const end = source.indexOf('RENDER.tasks=async()=>{', start);
assert(start >= 0 && end > start);
const advancedStart = source.indexOf('const advancedToggleMarkup=');
const advancedEnd = source.indexOf('const displayStableVersion=', advancedStart);
const renderer = source.slice(advancedStart, advancedEnd) + source.slice(start, end);
const base = {status:'ok',summary:'Everything ROMarr can check looks healthy.',
  checks_run:14,took_seconds:0.4,generated_at:'2026-12-14T21:30:00Z',findings:[],backup:{exists:false}};
const finding = (over={})=>({id:'x',severity:'error',title:'T',explanation:'E',fix:'F',detail:'',fixes:[],...over});
const action = (id,destructive=false)=>({id,label:id,destructive,confirm:'Sure?'});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
function fixture({reports=[base],doctor,revision,repair,attempt,confirm=true,translate={},language="en",shortDeadline=false,clock=false,storage=new Map()}={}) {
  const nodes=new Map(),buttons=new Map(),renderedButtons=[],calls=[],deadlines=[];
  const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  function node(id) {
    const n={id,disabled:false,_html:'',_text:'',onclick:null};
    Object.defineProperty(n,'textContent',{get(){return n._text;},set(v){n._text=String(v);n._html=esc(v);}});
    Object.defineProperty(n,'innerHTML',{get(){return n._html;},set(v){
      n._html=String(v);n._text='';
      let inTag=false;
      for(const ch of n._html){
        if(ch==='<')inTag=true;
        else if(ch==='>'&&inTag)inTag=false;
        else if(!inTag)n._text+=ch;
      }
      if(id==='page'){
        nodes.clear();nodes.set('#page',n);buttons.clear();renderedButtons.length=0;
        for(const match of n._html.matchAll(/id="([^"]+)"/g))nodes.set('#'+match[1],node('#'+match[1]));
        parseButtons(n._html,'header');
      }else if(id==='#health-findings'){
        for(const key of buttons.keys())if(key.startsWith('findings:'))buttons.delete(key);
        for(let i=renderedButtons.length-1;i>=0;i--)if(renderedButtons[i].group==='findings')renderedButtons.splice(i,1);
        parseButtons(n._html,'findings');
      }else if(id==='#health-summary'){
        nodes.delete('#health-backup-age');
        const age=n._html.match(/id="health-backup-age">([^<]*)</);
        if(age){const a=node('#health-backup-age');a.textContent=age[1];nodes.set(a.id,a);}
      }
    }});
    return n;
  }
  function parseButtons(html,group){
    // A finding's feedback belongs to its footer, beside the actions. Model
    // only nodes present in the renderer output and share one across its buttons.
    const parts=group==='findings'?[...html.matchAll(/<article[\s\S]*?<\/article>/g)].map(m=>m[0]):[html];
    for(const part of parts){
      const stack=[], pending=[];
      for(const match of part.matchAll(/<div\b[^>]*>|<\/div>|<button\b[^>]*data-fix="[^"]+"[^>]*>/g)){
        const tag=match[0];
        if(tag==='</div>'){stack.pop();continue;}
        if(tag.startsWith('<div')){
          const classes=(tag.match(/class="([^"]+)"/)?.[1]||'').split(' ');
          const parent=stack.at(-1)||null;
          const entry={classes,parentElement:parent,result:null,querySelector(selector){return selector==='.fix-result'?this.result:null;}};
          if(classes.includes('fix-result')&&parent&&/role="status"/.test(tag))parent.result=node('result');
          stack.push(entry);continue;
        }
        const id=tag.match(/data-fix="([^"]+)"/)[1], b=node(id);
        b.dataset={fix:id,destructive:tag.match(/data-destructive="([^"]+)"/)?.[1],
          confirm:tag.match(/data-confirm="([^"]+)"/)?.[1],feedbackTarget:tag.match(/data-feedback-target="([^"]+)"/)?.[1]};
        b.parentElement=stack.at(-1)||null;
        pending.push(b);
        buttons.set(group+':'+id,b);
        renderedButtons.push({group,button:b});
      }
      for(const b of pending){
        const parent=b.parentElement, footer=parent?.parentElement;
        b.result=parent?.querySelector('.fix-result')||footer?.querySelector('.fix-result')||null;
        if(group==='findings'){
          assert(parent?.classes.includes('health-actions'),'fix button outside actions');
          assert(footer?.classes.includes('health-finding-footer'),'actions outside finding footer');
          assert(footer.result,'feedback is not a sibling in the footer');
        }
      }
    }
  }
  const page=node('page');nodes.set('#page',page);
  let reportIndex=0;
  const j=async(url,options,requireSuccess)=>{
    calls.push({url,body:options?.body?JSON.parse(options.body):null,requireSuccess});
    let value;
    if(url.endsWith('/health/report'))value=reports[Math.min(reportIndex++,reports.length-1)];
    else if(url.endsWith('/doctor/scan'))value=doctor;
    else if(url.endsWith('/upgrades/revisions'))value=revision;
    else if(url.endsWith('/health/attempt'))value=attempt??{ok:true,request_id:require('node:crypto').randomUUID().replaceAll('-','')};
    else if(url.endsWith('/health/fix')){
      if(options?.method!=='POST')throw new Error('Health repairs require POST');
      value=typeof repair==='function'?repair(JSON.parse(options.body).id):repair;
    }
    if(value instanceof Error)throw value;
    return value;
  };
  const fetch=async(url,options)=>{
    let body=await (options?.signal?Promise.race([j(url,options,true),new Promise((_,reject)=>{
      options.signal.addEventListener('abort',()=>reject(new Error('aborted')),{once:true});
    })]):j(url,options,true));
    if(url.endsWith('/health/fix')&&body?.ok===true&&Number.isFinite(body.backup_saved_at)&&body.backup_age_seconds===undefined)
      body={...body,backup_age_seconds:Math.max(0,Date.now()/1000-body.backup_saved_at)};
    const status=body?.httpStatus||(body?.ok===false&&url.endsWith('/health/fix')?409:200);
    return {ok:status>=200&&status<300,status,json:async()=>body};
  };
  let mode='simple',clockOffset=0,interval=null;
  class TestDate extends Date { static now(){return Date.now()+clockOffset;} }
  const ctx={I18N:{language},crypto:require('node:crypto').webcrypto,ROMTHEME:{uiMode:()=>mode,setUiMode:value=>{mode=value;}},RENDER:{},activePage:'health',pageVersion:1,$:sel=>nodes.get(sel)||null,
    document:{querySelectorAll:selector=>selector==='#page [data-fix]'?renderedButtons.map(entry=>entry.button):[]},window:{confirm:message=>typeof confirm==='function'?confirm(message):confirm},
    j,fetch,esc,setTimeout:(fn,ms)=>{deadlines.push(ms);return setTimeout(fn,shortDeadline&&ms>=30000?5:ms);},clearTimeout,AbortController,fmtDateTime:s=>s,t:k=>translate[k]||k,fmt:n=>Number(n||0).toLocaleString('en-US'),fmtBytes:n=>n+' B'};
  if(storage)ctx.sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  if(clock){ctx.Date=TestDate;ctx.window.setInterval=fn=>{interval=fn;return 1;};ctx.window.clearInterval=()=>{interval=null;};}
  vm.createContext(ctx);
  // The test runs the checked-in renderer against a mock DOM. No caller can select the source file.
  vm.runInContext(renderer, ctx); // NOSONAR S1523: intentional execution of trusted test source.
  return {ctx,calls,deadlines,buttons,nodes,page,render:()=>ctx.RENDER.health(),
    get:id=>nodes.get('#'+id),click:id=>nodes.get('#'+id).onclick(),tick:ms=>{clockOffset+=ms;interval?.();}};
}
async function main(){
  let passed=0,registered=0;
  async function test(name,fn){registered++;if(process.argv[2]&&process.argv[2]!==name)return;await fn();console.log('PASS '+name);passed++;}
  await test('shared Advanced control',async()=>{
    const f=fixture();await f.render();
    assert.match(f.page.innerHTML,/class="update-head"/);
    assert.match(f.page.innerHTML,/class="health-scan-head"><h3>Backup and Support<\/h3><button[^>]*data-feedback-target="health-backup-result"/);
    assert.match(f.page.innerHTML,/id="health-backup-result" role="status"/);
    assert.match(f.page.innerHTML,/id="health-recheck"/);
    assert.match(f.page.innerHTML,/class="health-scan-head"><h3>Library Doctor<\/h3><button[^>]+id="run-library-doctor"[^>]+aria-label="Scan Library Doctor">Scan<\/button>/);
    assert.match(f.page.innerHTML,/class="health-scan-head"><h3>Revision Upgrades<\/h3><button[^>]+id="run-rev-upgrades"[^>]+aria-label="Scan Revision Upgrades">Scan<\/button>/);
    assert.match(f.page.innerHTML,/aria-controls="health-advanced-card"/);
    assert.match(f.page.innerHTML,/id="health-advanced-card"[^>]* hidden/);
    f.click('health-advanced-toggle');assert.equal(f.ctx.ROMTHEME.uiMode(),'advanced');
    f.click('health-advanced-toggle');assert.equal(f.ctx.ROMTHEME.uiMode(),'simple');
  });
  await test('minimum health check display and timestamps',async()=>{
    const f=fixture();const started=Date.now(),pending=f.render();
    assert.equal(f.get('health-recheck').hidden,true);
    assert(!f.get('health-summary').innerHTML.includes('Checks: Unknown'));
    await pending;assert(Date.now()-started>=950);
    assert.equal(f.get('health-recheck').hidden,false);
    assert(f.get('health-summary').innerHTML.includes('Last checked:'));
    assert(!f.get('health-summary').innerHTML.includes('Unknown'));
  });
  await test('health report timeout releases controls and permits retry',async()=>{
    const held=deferred(),f=fixture({reports:[held.promise,base],shortDeadline:true});
    await f.render();assert.equal(f.get('health-recheck').hidden,false);
    assert(f.get('health-report-feedback').innerHTML.includes('request timed out'));
    await f.click('health-recheck');assert(f.get('health-summary').innerHTML.includes('All Checks Passed'));
  });
  await test('unknown repair outcome requires a fresh report before retry',async()=>{
    const held=deferred();
    const issue={...base,findings:[finding({fixes:[action('release-update-lock',true)]})]};
    const f=fixture({reports:[issue,new Error('offline'),{...issue,repair_pending:true},base],repair:held.promise,shortDeadline:true});
    await f.render();
    const button=f.buttons.get('findings:release-update-lock');
    await button.onclick();
    assert(button.disabled);
    assert(f.get('health-action-result').innerHTML.includes('Unknown'));
    assert.match(f.get('health-action-result').innerHTML,/<p class="help health-feedback-hint">Use Check Again before retrying\.<\/p>/);
    assert.equal(f.get('health-recheck').disabled,false);
    await button.onclick();
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/fix')).length,1);
    await f.click('health-recheck');
    assert(!f.buttons.get('header:create-backup').disabled);
    await f.click('health-recheck');
    assert(!f.buttons.get('header:create-backup').disabled);
    assert(f.buttons.get('findings:release-update-lock').disabled);
    await f.click('health-recheck');
    assert(!f.buttons.get('header:create-backup').disabled);
    assert(!f.buttons.has('findings:release-update-lock'));
    assert(f.get('health-action-result').innerHTML.includes('Unknown'));
    assert(!f.get('health-action-result').innerHTML.includes('Check again before retrying.'));
    assert(!f.get('health-action-result').innerHTML.includes('Use Check Again before retrying.'));
  });
  await test('server unknown repair outcome preserves the request ID',async()=>{
    const issue={...base,findings:[finding({fixes:[action('retry-task:FailedDownloads')]})]};
    let confirmed=false,requests=0;
    const f=fixture({reports:[issue,issue],confirm:()=>confirmed,
      repair:()=>++requests===1?{ok:false,unknown_outcome:true,message:'The action outcome is unknown.'}:{ok:true,message:'Done'}});
    await f.render();
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert(f.get('health-action-result').innerHTML.includes('Unknown'));
    assert(f.buttons.get('findings:retry-task:FailedDownloads').disabled);
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/fix')).length,1);
    await f.click('health-recheck');
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/fix')).length,1);
    confirmed=true;
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    const repairs=f.calls.filter(c=>c.url.endsWith('/health/fix'));
    assert.equal(repairs.length,2);assert.notEqual(repairs[0].body.request_id,repairs[1].body.request_id);
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/attempt')).length,2);
    assert(f.get('health-action-result').innerHTML.includes('Done'));
  });
  await test('settled refusal is shown after navigation',async()=>{
    const held=deferred();
    const f=fixture({reports:[base,base],repair:held.promise});
    await f.render();
    const pending=f.buttons.get('header:create-backup').onclick();
    await new Promise(setImmediate);
    f.ctx.pageVersion=2;
    await f.render();
    held.resolve({ok:false,message:'No persisted state.'});await pending;
    await new Promise(setImmediate);
    assert(f.get('health-backup-result').innerHTML.includes('Backup Failed'));
    assert(f.get('health-backup-result').innerHTML.includes('No persisted state.'));
  });
  await test('backup age remains correct with a skewed browser clock',async()=>{
    const f=fixture({clock:true,reports:[{...base,backup:{exists:true,age_seconds:3600}}],
      repair:{ok:true,message:'Saved',backup_saved_at:Date.now()/1000,backup_age_seconds:0}});
    f.tick(7200000);await f.render();
    assert.notEqual(f.get('health-backup-age').textContent,'Just now');
    await f.buttons.get('header:create-backup').onclick();
    assert.equal(f.get('health-backup-age').textContent,'Just now');
    assert.equal(f.get('health-backup-row-age').textContent,'Just now');
  });
  await test('Doctor has a separate longer deadline',async()=>{
    const held=deferred(),f=fixture({doctor:held.promise});
    await f.render();
    assert(f.deadlines.includes(60000));
    const pending=f.click('run-library-doctor');
    try{
      assert.equal(f.deadlines.at(-1),600000);
      assert(f.get('run-library-doctor').disabled);
      await f.click('run-library-doctor');
      assert.equal(f.calls.filter(c=>c.url.endsWith('/doctor/scan')).length,1);
    }finally{
      held.resolve({ok:true,total_files:1,health_score:100,summary:{}});
      await pending;
    }
    assert(!f.get('run-library-doctor').disabled);
    assert(f.get('doctor-out').innerHTML.includes('Health Score'));
  });
  await test('malformed repair and navigation retain repair guard',async()=>{
    const issue={...base,findings:[finding({fixes:[action('release-update-lock',true)]})]};
    const held=deferred(),f=fixture({reports:[issue,issue,base],repair:held.promise});
    await f.render();
    const pending=f.buttons.get('findings:release-update-lock').onclick();
    f.ctx.pageVersion=2;
    const returning=f.render();
    assert(f.buttons.get('header:create-backup').disabled);
    await f.buttons.get('header:create-backup').onclick();
    // Let the server-issued ID resolve before counting the actual POSTs.
    await new Promise(setImmediate);
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/attempt')).length,1);
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/fix')).length,1);
    await returning;
    assert(!f.buttons.get('header:create-backup').disabled);
    assert(f.buttons.get('findings:release-update-lock').disabled);
    held.resolve({});await pending;
    assert(f.get('health-action-result').innerHTML.includes('Unknown'));
    assert(!f.buttons.get('header:create-backup').disabled);
    const malformed=fixture({reports:[issue,base],repair:{}});
    await malformed.render();
    await malformed.buttons.get('findings:release-update-lock').onclick();
    assert(!malformed.buttons.get('header:create-backup').disabled);
    assert(malformed.buttons.get('findings:release-update-lock').disabled);
    assert(malformed.get('health-action-result').innerHTML.includes('Unknown'));
    await malformed.click('health-recheck');
    assert(!malformed.buttons.get('header:create-backup').disabled);
  });
  await test('ordinary repairs and backups have independent guards',async()=>{
    const ordinary=deferred(),backup=deferred();
    const issue={...base,findings:[finding({fixes:[action('retest-client:one'),action('create-backup')]})]};
    const f=fixture({reports:[issue,base],repair:id=>id==='create-backup'?backup.promise:ordinary.promise});
    await f.render();
    const normal=f.buttons.get('findings:retest-client:one'),top=f.buttons.get('header:create-backup');
    const p=normal.onclick();
    assert(normal.disabled&&!top.disabled);
    const b=top.onclick();
    assert(normal.disabled&&top.disabled);
    await f.buttons.get('findings:create-backup').onclick();
    // Let the server-issued ID resolve before counting the actual POSTs.
    await new Promise(setImmediate);
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/attempt')).length,2);
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/fix')).length,2);
    backup.resolve({ok:true,message:'Backup saved.'});await b;
    assert(normal.disabled&&!top.disabled);
    ordinary.resolve({ok:false,message:'Still unavailable'});await p;
    assert(!normal.disabled&&!top.disabled);
  });
  await test('connection retest remains available during blocked task',async()=>{
    const held=deferred();
    const issue={...base,findings:[finding({fixes:[action('retry-task:ImportCompleted'),action('retest-client:one')]})]};
    const f=fixture({reports:[issue,issue],repair:id=>id==='retry-task:ImportCompleted'?held.promise:{ok:false,message:'Still unavailable'}});
    await f.render();
    const task=f.buttons.get('findings:retry-task:ImportCompleted'),retest=f.buttons.get('findings:retest-client:one');
    const p=task.onclick();
    try{
      assert(task.disabled&&!retest.disabled);
      await retest.onclick();
      assert(task.disabled&&!retest.disabled);
      assert.equal(f.calls.filter(c=>c.body?.id==='retest-client:one').length,1);
    }finally{held.resolve({ok:false,message:'Task failed'});await p;}
    const observed=fixture({reports:[{...issue,nonbackup_repair_pending:true,ordinary_repair_pending:true,connection_pending:false}]});
    await observed.render();
    assert(observed.buttons.get('findings:retry-task:ImportCompleted').disabled);
    assert(!observed.buttons.get('findings:retest-client:one').disabled);
  });
  await test('inline backup retains separate visible result during ordinary repair',async()=>{
    const ordinary=deferred(),backup=deferred();
    const issue={...base,findings:[finding({fixes:[action('release-update-lock',true),action('create-backup')]})]};
    const f=fixture({reports:[issue,base],repair:id=>id==='create-backup'?backup.promise:ordinary.promise});
    await f.render();
    const p=f.buttons.get('findings:release-update-lock').onclick();
    const b=f.buttons.get('findings:create-backup').onclick();
    ordinary.resolve({ok:true,message:'Lock released.'});await p;
    backup.resolve({ok:true,message:'Backup saved.',retention_warning:true});await b;
    assert(f.get('health-action-result').textContent.includes('Lock released.'));
    assert(f.get('health-inline-backup-result').textContent.includes('Backup Saved'));
    const timed=fixture({reports:[issue],repair:{}});await timed.render();
    await timed.buttons.get('findings:create-backup').onclick();
    assert(timed.get('health-inline-backup-result').textContent.includes('Unknown'));
    assert(timed.buttons.get('findings:create-backup').disabled);
    assert(!timed.buttons.get('findings:release-update-lock').disabled);
  });
  await test('repair finishing during navigation queues a second report',async()=>{
    const ordinary=deferred(),stale=deferred();
    const issue={...base,findings:[finding({fixes:[action('release-update-lock',true)]})]};
    const f=fixture({reports:[issue,stale.promise,base],repair:ordinary.promise});
    await f.render();
    const p=f.buttons.get('findings:release-update-lock').onclick();
    f.ctx.pageVersion=2;
    const returning=f.render();
    ordinary.resolve({ok:true,message:'Lock released.'});await p;
    stale.resolve(issue);await returning;
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/report')).length,3);
    assert(!f.buttons.has('findings:release-update-lock'));
  });
  await test('backup age includes report probe time',async()=>{
    const f=fixture({reports:[{...base,generated_at:'2026-12-14T21:30:20Z',backup:{exists:true,age_seconds:55,observed_at:'2026-12-14T21:30:00Z'}}]});
    await f.render();assert.equal(f.get('health-backup-age').textContent,'1 min ago');
    const french=fixture({language:'fr',reports:[{...base,backup:{exists:true,age_seconds:120}}]});
    await french.render();
    assert.equal(french.get('health-backup-age').textContent,new Intl.RelativeTimeFormat('fr',{style:'short',numeric:'always'}).format(-2,'minute'));
  });
  await test('Doctor distinguishes file cap from access problems',async()=>{
    const f=fixture({doctor:{ok:true,total_files:2,files_checked:2,health_score:100,summary:{},partial:true,truncated:true,roots:[{path:'/missing',ok:false,error:'PermissionError'}]}});
    await f.render();await f.click('run-library-doctor');const html=f.get('doctor-out').innerHTML;
    assert(html.includes('Increase the scan limit (ROMARR_DOCTOR_MAX_FILES) to check more files.'));
    assert(html.includes('Some files or folders could not be checked.'));
    const failed=fixture({doctor:{ok:false,httpStatus:409,error:'No root could be scanned',coverage_errors:[{path:'/fixture',reason:'PermissionError'}]}});
    await failed.render();await failed.click('run-library-doctor');
    assert(failed.get('doctor-out').innerHTML.includes('Scan Issues'));
    assert(failed.get('doctor-out').innerHTML.includes('PermissionError'));
    assert(!failed.get('doctor-out').innerHTML.includes('Health Score'));
  });
  await test('uncertain repair reuses attempt ID after a fresh report',async()=>{
    const issue={...base,findings:[finding({fixes:[action('retry-task:FailedDownloads')]})]};
    let requests=0;
    const f=fixture({reports:[issue,issue,issue],repair:()=>++requests===1?{}:{ok:false,message:'Refused'}});
    await f.render();await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    await f.click('health-recheck');await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    const ids=f.calls.filter(c=>c.url.endsWith('/health/fix')).map(c=>c.body.request_id);
    assert.equal(ids.length,3);assert.equal(ids[0],ids[1]);assert.notEqual(ids[1],ids[2]);
    assert.equal(f.calls.filter(c=>c.url.endsWith("/health/attempt")).length,2);
    let n=0;
    const expired=fixture({clock:true,reports:[issue,issue],repair:()=>++n===1?{}:n===2?{ok:false,message:'Expired request',request_expired:true}:{ok:false,message:'Refused'}});
    await expired.render();await expired.buttons.get('findings:retry-task:FailedDownloads').onclick();
    expired.tick(3601000);
    await expired.click('health-recheck');await expired.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert(expired.buttons.get('findings:retry-task:FailedDownloads').disabled);
    await expired.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert.equal(n,2);
    await expired.click('health-recheck');await expired.buttons.get('findings:retry-task:FailedDownloads').onclick();
    const replay=expired.calls.filter(c=>c.url.endsWith('/health/fix')).map(c=>c.body.request_id);
    assert.equal(replay[0],replay[1]);assert.notEqual(replay[1],replay[2]);
    assert.equal(expired.calls.filter(c=>c.url.endsWith('/health/attempt')).length,2);
    const noToken=fixture({reports:[issue],attempt:{httpStatus:503,error:'Unavailable'},repair:{ok:true}});
    await noToken.render();await noToken.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert.equal(noToken.calls.filter(c=>c.url.endsWith('/health/fix')).length,0);
  });
  await test('refused backup during navigation does not restore old timestamp',async()=>{
    const held=deferred();let requests=0;
    const f=fixture({reports:[base,base],repair:()=>++requests===1?{ok:true,message:'Saved',backup_saved_at:Date.now()/1000}:held.promise});
    await f.render();await f.buttons.get('header:create-backup').onclick();
    const p=f.buttons.get('header:create-backup').onclick();
    f.ctx.pageVersion=2;await f.render();
    assert.equal(f.get('health-backup-row-age').textContent,'None yet');
    held.resolve({ok:false,message:'Refused'});await p;
    assert.equal(f.get('health-backup-row-age').textContent,'None yet');
    assert.equal(f.get('health-backup-age').textContent,'None yet');
    // A server-successful backup may finish after a stale backup report
    // started, even if the browser clock differs from the server.
    const successful=deferred(),stale=deferred();
    const late=fixture({clock:true,reports:[base,stale.promise],repair:successful.promise});
    late.tick(360000);
    await late.render();
    const saving=late.buttons.get('header:create-backup').onclick();
    late.ctx.pageVersion=2;const report=late.render();
    successful.resolve({ok:true,message:'Saved',backup_saved_at:Date.now()/1000});
    await saving;
    stale.resolve(base);await report;
    assert.notEqual(late.get('health-backup-row-age').textContent,'None yet');
  });
  await test('invalid report duration is rejected',async()=>{
    for(const took_seconds of ['unknown',-1,null]){
      const f=fixture({reports:[{...base,took_seconds}]});
      await f.render();
      assert(f.get('health-summary').innerHTML.includes('Health Check Failed'));
    }
  });
  await test('report severity and escaping',async()=>{
    for(const [status,dot] of [['ok','current'],['warning','warning'],['error','failed']]){
      const f=fixture({reports:[{...base,status,findings:[finding({title:'<img src=x>',detail:'<script>bad()</script>',
        fixes:[action('release-update-lock',true)]})]}]});
      await f.render();
      assert(f.get('health-summary').innerHTML.includes('data-state="'+dot+'"'));
      assert(f.get('health-summary').innerHTML.includes('aria-hidden="true">'+(status==='ok'?'✓':'⚠')+'</span>'));
      assert(f.get('health-findings').innerHTML.includes('&lt;img src=x&gt;'));
      assert(!f.get('health-findings').innerHTML.includes('<script>'));
      assert(f.get('health-findings').innerHTML.includes('data-destructive="1"'));
      assert(f.page.innerHTML.includes('id="health-support-download"'));
      assert(f.get('health-findings').innerHTML.includes('Technical Details'));
    }
  });
  await test('healthy report and failed report recovery retain tools',async()=>{
    const f=fixture({reports:[new Error('offline'),base]});await f.render();
    assert(f.get('health-summary').innerHTML.includes('Health Check Failed'));
    assert(f.get('health-summary').innerHTML.includes('aria-hidden="true">⚠</span>'));
    assert.equal(f.get('health-backup-row-age').textContent,'Unknown');
    assert(f.get('run-library-doctor')&&f.get('run-rev-upgrades'));
    await f.click('health-recheck');assert.equal(f.get('health-findings').innerHTML,'');assert.equal(f.get('health-findings').hidden,true);
    assert.equal(f.get('health-backup-row-age').textContent,'None yet');
    const known=fixture({clock:true,reports:[
      {...base,backup:{exists:true,age_seconds:120}},
      new Error('offline'),
    ]});
    await known.render();await known.click('health-recheck');
    assert(known.get('health-backup-row-age').textContent.startsWith('Last known:'));
  });
  await test('backup updates header and blocks duplicate clicks',async()=>{
    const d=deferred();
    const f=fixture({reports:[{...base,findings:[finding({fixes:[action('create-backup')]})]}],repair:d.promise,clock:true});
    await f.render();const top=f.buttons.get('header:create-backup'),other=f.buttons.get('findings:create-backup');
    const pending=top.onclick();assert(top.disabled&&other.disabled);
    await other.onclick();d.resolve({ok:true,message:'Settings backup created. Original key required.',backup:'backup.json',backup_saved_at:Date.now()/1000,encrypted:true});await pending;
    assert.equal(f.get('health-backup-age').textContent,'Just now');
    assert.equal(f.get('health-backup-row-age').textContent,'Just now');
    assert(f.get('health-backup-result').textContent.includes('Backup Saved'));
    assert(f.get('health-backup-result').textContent.includes('Original key required.'));
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/fix')).length,1);
    assert.equal(f.calls.at(-1).body.id,'create-backup');
    assert.equal(f.calls.at(-1).body.confirm,false);
    assert.match(f.calls.at(-1).body.request_id,/^[0-9a-f]{32}$/);
    assert(!top.disabled&&!other.disabled);
    f.tick(120000);assert.equal(f.get('health-backup-age').textContent,'2 min ago');
    assert.equal(f.get('health-backup-row-age').textContent,'2 min ago');
  });
  await test('failed repair retains server refusal and backup age',async()=>{
    const f=fixture({repair:{ok:false,message:'No persisted state.'}});await f.render();
    const b=f.buttons.get('header:create-backup');await b.onclick();
    assert(f.get('health-backup-result').textContent.includes('Backup Failed'));assert(f.get('health-backup-result').textContent.includes('No persisted state.'));assert.equal(f.get('health-backup-age').textContent,'None yet');
    assert.equal(f.get('health-backup-row-age').textContent,'None yet');
  });
  await test('canceled destructive action sends no request',async()=>{
    const f=fixture({reports:[{...base,findings:[finding({fixes:[action('release-update-lock',true)]})]}],confirm:false});
    await f.render();await f.buttons.get('findings:release-update-lock').onclick();
    assert.equal(f.calls.length,1);
  });
  await test('confirmed repair refreshes only report while scan is running',async()=>{
    const d=deferred(),f=fixture({reports:[{...base,findings:[finding({fixes:[action('release-update-lock',true)]})]},base],
      repair:{ok:true,message:'Lock released.'},doctor:d.promise});
    await f.render();const scan=f.get('doctor-out');const pending=f.click('run-library-doctor');
    await f.buttons.get('findings:release-update-lock').onclick();
    assert.equal(f.calls.find(c=>c.url.endsWith('/health/fix')).body.confirm,true);
    assert.equal(f.get('doctor-out'),scan);
    assert(f.get('health-action-result').textContent.includes('Lock released.'));
    d.resolve({ok:true,total_files:2,health_score:100,summary:{}});await pending;
    assert(scan.innerHTML.includes('100/100'));await f.click('health-recheck');assert(scan.innerHTML.includes('100/100'));
  });
  await test('revision failure, malformed response, empty and healthy scans distinguished',async()=>{
    for(const [revision,expected] of [[new Error('offline'),'Revision Scan Failed'],
      [{error:'unavailable'},'Revision Scan Failed'],[{scanned:0,upgradeable_count:0,opportunities:[]},'No games were available to scan.'],
      [{scanned:3,upgradeable_count:0,opportunities:[]},'No non-retail releases found']]){
      const f=fixture({revision});await f.render();await f.click('run-rev-upgrades');
      assert(f.get('upgrades-out').innerHTML.includes(expected));
    }
    const httpFailure=fixture({revision:{httpStatus:503,scanned:3,upgradeable_count:0,opportunities:[]}});
    await httpFailure.render();await httpFailure.click('run-rev-upgrades');
    assert(httpFailure.get('upgrades-out').innerHTML.includes('Revision Scan Failed'));
    const partial=fixture({revision:{scanned:0,upgradeable_count:0,opportunities:[],partial:true,stale:true,unclassified_count:2}});
    await partial.render();await partial.click('run-rev-upgrades');
    assert(partial.get('upgrades-out').innerHTML.includes('Some library data is missing.'));
    assert(partial.get('upgrades-out').innerHTML.includes('Library data is out of date.'));
    assert(partial.get('upgrades-out').innerHTML.includes('2 games have no filename'));
    const replaced=fixture({revision:{scanned:0,upgradeable_count:0,opportunities:[],partial:true,snapshot_replaced:true,catalogue_partial:false}});
    await replaced.render();await replaced.click('run-rev-upgrades');
    assert(replaced.get('upgrades-out').innerHTML.includes('The library changed during this scan.'));
    assert(!replaced.get('upgrades-out').innerHTML.includes('Some library data is missing.'));
    {
    }
  });
  await test('revision display cap and localized count',async()=>{
    const opportunities=Array.from({length:26},(_,i)=>({title:'Game '+i,platform:'X',current_tier:'beta'}));
    const f=fixture({revision:{scanned:50,upgradeable_count:26,opportunities},
      translate:{'Showing {shown} of {total} candidates.':'{total} insgesamt, {shown} angezeigt.'}});
    await f.render();await f.click('run-rev-upgrades');
    assert(f.get('upgrades-out').innerHTML.includes('26 insgesamt, 25 angezeigt.'));
    assert.equal((f.get('upgrades-out').innerHTML.match(/<li>/g)||[]).length,25);
    const markup=f.get('upgrades-out').innerHTML;
    assert(markup.includes('<b>50</b><span>Games Checked</span>'));
    assert(markup.includes('<b style="color:var(--warn)">26</b><span>Potential Upgrades</span>'));
    assert(markup.includes('class="health-revision-list"'));
    assert(markup.includes('<span class="pill queued">Beta</span> → <span class="pill">Retail</span>'));
    const none=fixture({revision:{scanned:3,upgradeable_count:0,opportunities:[]}});
    await none.render();await none.click('run-rev-upgrades');
    assert(none.get('upgrades-out').innerHTML.includes('<b>0</b><span>Potential Upgrades</span>'));
    assert(!none.get('upgrades-out').innerHTML.includes('health-revision-list'));
  });
  await test('Doctor score and estimates distinguish incomplete and unhealthy scans',async()=>{
    for(const [doctor,expected] of [[{ok:true,total_files:10,health_score:0,summary:{broken_cues:4}},'<b style="color:var(--warn)">0/100</b>'],
      [{ok:true,total_files:10,health_score:100,truncated:true,summary:{}},'Partial Health Score'],
      [{ok:true,total_files:0,health_score:100,summary:{}},'<b>Unavailable</b>'],
      [{ok:true,total_files:10,health_score:100,summary:{estimated_compression_savings_bytes:100}},'~100 B']]){
      const f=fixture({doctor});await f.render();await f.click('run-library-doctor');assert(f.get('doctor-out').innerHTML.includes(expected));
    }
    const partial=fixture({doctor:{ok:true,total_files:2,files_checked:1,files_skipped:1,partial:true,health_score:100,summary:{},roots:[{path:'/library',ok:true,partial:true,files_checked:1}],coverage_errors:[{path:'/library/file',reason:'PermissionError'}]}});
    await partial.render();await partial.click('run-library-doctor');
    assert(partial.get('doctor-out').innerHTML.includes('<b>100/100</b><span>Partial Health Score</span>'));
    assert(partial.get('doctor-out').innerHTML.includes('PermissionError'));
    assert(partial.get('doctor-out').innerHTML.includes('Skipped Files: 1'));
    assert(!partial.get('doctor-out').innerHTML.includes('href="#conversion"'));
    const convertible=fixture({doctor:{ok:true,total_files:67,health_score:100,summary:{compressible_disc_count:67,estimated_compression_savings_bytes:100}}});
    await convertible.render();await convertible.click('run-library-doctor');
    assert(convertible.get('doctor-out').innerHTML.includes('href="#conversion"'));
    assert(convertible.get('doctor-out').innerHTML.includes('67 discs'));
    const sample=fixture({doctor:{ok:true,total_files:67,health_score:100,summary:{compressible_disc_count:67,estimated_compression_savings_bytes:100},roots:[{path:'/library/<root>',ok:true,files_checked:67},{path:'/offline',ok:false,partial:true,error:'PermissionError'}],compressible_discs:[{path:'/library/<root>/game.cue',estimated_savings_bytes:100},{path:'C:'+String.fromCharCode(92)+'games'+String.fromCharCode(92)+'game.iso',estimated_savings_bytes:50}]}});
    await sample.render();await sample.click('run-library-doctor');
    const markup=sample.get('doctor-out').innerHTML;
    assert(markup.includes('Discs That Can Be Compressed (2 of 67)'));
    assert(markup.includes('<details class="doctor-compression">'));
    assert(markup.includes('Review Compression'));
    assert(markup.indexOf('doctor-compression')<markup.indexOf('Library Folders (2)'));
    assert(markup.includes('Library Folders (2)'));
    assert(markup.includes('Partial Health Score'));
    assert(markup.includes('<b>game.cue</b>'));
    assert(markup.includes('<b>game.iso</b>'));
    assert(markup.includes('<span>Access Denied</span>'));
    assert(markup.includes('PermissionError'));
    assert(!markup.includes('PermissionError (partial)'));
    assert(!markup.includes('/library/<root>'));
    assert(markup.includes('class="health-detail-value">67</b>'));
  });
  await test('Doctor root errors use plain language and preserve original diagnostics',async()=>{
    const errors=[['PermissionError','Access Denied'],['FileNotFoundError','Path Not Found'],['NotADirectoryError','Folder Unavailable'],['IsADirectoryError','Expected a File'],['TimeoutError','Access Timed Out'],['File limit reached','Scan Limit Reached'],['Library path does not exist: /share','Library Path Unavailable'],['OSError','Path Not Checked'],['<unknown>','Path Not Checked']];
    const f=fixture({doctor:{ok:true,total_files:1,files_checked:1,partial:true,health_score:100,summary:{},roots:errors.map(([error],i)=>({path:'/root'+i,ok:false,partial:true,error})),coverage_errors:[{path:'/root0',reason:'PermissionError'}]}});
    await f.render();await f.click('run-library-doctor');const markup=f.get('doctor-out').innerHTML;
    for(const [raw,label] of errors)assert(markup.includes('<span>'+label+'</span>'),raw);
    assert(markup.includes('Scan Issues (9 shown)'));assert(markup.includes('&lt;unknown&gt;'));
    assert.equal((markup.match(/PermissionError/g)||[]).length,1);
    const failed=fixture({doctor:{ok:false,error:'No configured library root could be scanned.',roots:[{path:'/unavailable',ok:false,error:'PermissionError'}]}});
    await failed.render();await failed.click('run-library-doctor');
    assert(failed.get('doctor-out').innerHTML.includes('/unavailable'));
    assert(failed.get('doctor-out').innerHTML.includes('PermissionError'));
    const many=Array.from({length:201},(_,i)=>({path:'/offline/'+i,reason:'PermissionError'}));
    const capped=fixture({doctor:{ok:true,total_files:201,files_checked:201,health_score:100,
      summary:{empty_files:201},coverage_errors:many,empty_files:many.map(row=>row.path)}});
    await capped.render();await capped.click('run-library-doctor');
    const cappedMarkup=capped.get('doctor-out').innerHTML;
    assert(cappedMarkup.includes('Scan Issues (200 of 201 shown)'));
    assert(cappedMarkup.includes('Empty Files (200 of 201 shown)'));
  });
  await test('navigation prevents late scan write',async()=>{
    const d=deferred(),f=fixture({revision:d.promise});await f.render();const pending=f.click('run-rev-upgrades');
    f.ctx.activePage='stats';f.ctx.pageVersion=2;d.resolve({scanned:1,upgradeable_count:0,opportunities:[]});await pending;
    assert(f.get('upgrades-out').innerHTML.includes('Scanning…'));
    const held=deferred(),same=fixture({revision:held.promise});
    await same.render();const old=same.get('run-rev-upgrades');const inFlight=same.click('run-rev-upgrades');
    same.ctx.pageVersion=2;held.resolve({scanned:1,upgradeable_count:0,opportunities:[]});await inFlight;
    assert(same.get('upgrades-out').innerHTML.includes('Scanning…'));
    assert(old.disabled);
  });
  await test('malformed Doctor data recovers and scan error retains server reason',async()=>{
    for(const doctor of [{ok:true,total_files:10,roots:'bad'},{httpStatus:503,error:'Library storage unavailable'}]){
      const f=fixture({doctor});await f.render();await f.click('run-library-doctor');
      assert(f.get('doctor-out').innerHTML.includes('Library Scan Failed'));
      assert(f.get('doctor-out').innerHTML.includes('Technical Details'));
      assert(!f.get('run-library-doctor').disabled);
    }
  });
  await test('empty Doctor and fresh backup age are explicit',async()=>{
    const f=fixture({reports:[{...base,backup:{exists:true,age_seconds:0}}],doctor:{ok:true,total_files:0,summary:{}}});
    await f.render();await f.click('run-library-doctor');
    assert(f.get('doctor-out').innerHTML.includes('No files were checked.'));
    assert.equal(f.get('health-backup-age').textContent,'Just now');
    assert(f.get('health-summary').innerHTML.includes('All Checks Passed'));
  });
  await test('rejected action retains HTTP detail',async()=>{
    const f=fixture({repair:{httpStatus:403,error:'Forbidden'}});await f.render();
    const btn=f.buttons.get('header:create-backup');await btn.onclick();
    assert(f.get('health-backup-result').innerHTML.includes('Backup Failed'));
    assert(f.get('health-backup-result').innerHTML.includes('HTTP 403: Forbidden'));
    const refused=fixture({reports:[{...base,findings:[finding({fixes:[action('release-update-lock',true)]})]}],
      repair:{ok:false,message:'Make a backup first.',needs_backup:true}});
    await refused.render();const lock=refused.buttons.get('findings:release-update-lock');await lock.onclick();
    assert(lock.result,'the renderer must supply a finding feedback node');
    assert.match(lock.result.innerHTML,/<p class="help health-feedback-hint">Make a backup first\.<\/p>/);
    assert(!refused.get('health-action-result').textContent.includes('Make a backup first'));
    assert(!lock.disabled);
    // A definitive backup-required refusal ends the first attempt; a new
    // confirmed attempt after saving a backup must use a new server ID.
    const issue={...base,findings:[finding({fixes:[action('release-update-lock',true)]})]};
    let attempts=0;
    const retry=fixture({reports:[issue,base],repair:id=>id==='create-backup'
      ?{ok:true,message:'Saved',backup_saved_at:Date.now()/1000}
      :++attempts===1?{ok:false,needs_backup:true,message:'Make a backup first.'}
      :{ok:true,message:'Released.'}});
    await retry.render();
    await retry.buttons.get('findings:release-update-lock').onclick();
    await retry.buttons.get('header:create-backup').onclick();
    await retry.buttons.get('findings:release-update-lock').onclick();
    const releases=retry.calls.filter(c=>c.body?.id==='release-update-lock');
    assert.equal(releases.length,2);assert.notEqual(releases[0].body.request_id,releases[1].body.request_id);
    assert.equal(retry.calls.filter(c=>c.url.endsWith('/health/attempt')).length,3);
  });
  await test('finding status and optional context preserve actionability',async()=>{
    const f=fixture({reports:[{...base,status:'error',findings:[
      finding({id:'unreachable:client:example',severity:'error',title:'Download Client is not answering',explanation:'Duplicate explanation',fix:'Check the address.',detail:'HTTP 503',fixes:[action('retest-client:example')]}),
      finding({id:'backup',severity:'warning',title:'Settings backup is old',explanation:'Backup age',fix:'Create a backup.',fixes:[action('create-backup')]}),
      finding({id:'tool:rar-blocked',severity:'warning',title:'Archive reader required',explanation:'A RAR import needs a reader.',fix:'Install a compatible reader and retry.'}),
      finding({id:'queue:failures',severity:'info',title:'5 downloads failed',explanation:'Repeated failures',fix:'Check History.'}),
      finding({id:'config:url:download_clients:example',severity:'error',title:'A download client has an address that is not a web address',explanation:'The address must start with http:// or https://.',fix:'Correct the address under Settings → Download Clients.',affected:'Download Client 2: <example>'}),
      finding({id:'credentials:client:example',severity:'error',title:"Download Client refused ROMarr's sign-in",explanation:'Credentials refused',fix:'Check credentials.',fixes:[action('retest-client:example')]}),
      finding({id:'multi-action',severity:'warning',title:'Multiple actions',explanation:'',fix:'Choose an action.',fixes:[action('first'),action('second',true)]}),
      finding({id:'unreachable:clamav',severity:'warning',title:'The virus scanner is not answering',explanation:'Imports wait unscanned.',fix:'Start the scanner.'})]}]});
    await f.render();const markup=f.get('health-findings').innerHTML;
    assert(markup.includes('role="img" aria-label="Problem">⚠</span>'));
    for(const value of ['Download Client','Connection Failed','Settings Backup','Backup Outdated','Archive Extraction','Reader Missing','A RAR import needs a reader.','Install a compatible reader and retry.','Check History.','Repeated failures','Imports wait unscanned.','HTTP 503','Check the address.'])assert(markup.includes(value),value);
    for(const value of ['class="pill','What to do:','Duplicate explanation','7-Zip is not installed','Backup age'])assert(!markup.includes(value),value);
    assert(!markup.includes('role="img" aria-label="Problem">✕'));
    assert(!markup.includes('data-finding="tool:7z"'));
    assert.match(markup,/class="health-finding" data-sev="warning" data-finding="backup"/);
    assert.match(markup,/class="health-finding-group" aria-label="Download Client"/);
    assert.equal((markup.match(/class="health-finding-title">Download Client<\/span>/g)||[]).length,1);
    assert.match(markup,/data-finding="config:url:download_clients:example"/);
    assert(markup.includes('Invalid Address'));
    assert(markup.includes('Affected: Download Client 2: &lt;example&gt;'));
    assert.match(markup,/data-fix="retest-client:example"[^>]*>Test Again<\/button>/);
    assert.equal((markup.match(/data-fix="retest-client:example"/g)||[]).length,1);
    assert(markup.includes('Credentials refused'));
    assert.match(markup,/data-fix="create-backup"[^>]*>Back Up<\/button>/);
    assert(markup.includes('The address must start with http:// or https://.'));
    assert(!markup.includes('A download client has an address that is not a web address'));
    assert.match(markup,/class="health-finding" data-sev="warning" data-finding="multi-action"/);
    assert.match(markup,/class="health-actions health-actions-multiple"><button[^>]*data-fix="first"/);
    assert.match(markup,/class="health-finding" data-sev="error" data-finding="unreachable:client:example"/);
    assert(!markup.includes('health-finding-inline'));
    assert.match(markup,/class="health-finding-footer health-finding-paired"><details class="health-technical"><summary aria-controls="health-finding-detail-0">Technical Details<\/summary><\/details><div class="health-actions">/);
    assert.match(markup,/id="health-finding-detail-0" class="help health-technical-content"><code>HTTP 503<\/code>/);
  });
  await test('unknown and credential findings preserve meaning and escape contents',async()=>{
    const f=fixture({reports:[{...base,status:'error',findings:[
      finding({id:'credentials:indexer:one',title:"Indexer <X> refused ROMarr's sign-in",explanation:'Credentials refused',fix:'Check your key'}),
      finding({id:'unknown',title:'Unfamiliar issue',explanation:'Preserve explanation',fix:'Preserve action'})]}]});
    await f.render();const markup=f.get('health-findings').innerHTML;
    for(const value of ['Indexer &lt;X&gt;','Authentication Failed','Credentials refused','Check your key','Unfamiliar issue','Preserve explanation','Preserve action'])assert(markup.includes(value),value);
  });

  await test('rate limited retry preserves the original attempt ID',async()=>{
    const now=Date.now()/1000,storage=new Map(),old={instance:'a'.repeat(32),sequence:8},fresh={instance:'b'.repeat(32),sequence:1};
    const before={...base,backup:{exists:false,observed_timestamp:now-5,backup_order:old}};
    let n=0;
    const f=fixture({storage,reports:[before,before],repair:()=>++n===1?{}:{httpStatus:429,error:'rate limited'}});
    await f.render();
    await f.buttons.get('header:create-backup').onclick();
    await f.click('health-recheck');
    await f.buttons.get('header:create-backup').onclick();
    assert(f.get('health-backup-result').textContent.includes('HTTP 429'));
    const original=f.calls.filter(c=>c.url.endsWith('/health/fix')).map(c=>c.body.request_id);
    assert.equal(original.length,2);assert(original.every(id=>id===original[0]));
    const savedState=JSON.parse(storage.get('romarr-health-attempts-v1'));
    assert(savedState.dispatched.includes('create-backup'));
    const reload=fixture({storage,reports:[before],repair:{ok:true,message:'Saved',backup_published_at:now,
      backup_saved_at:now,backup_age_seconds:0,backup_order:fresh}});
    await reload.render();await reload.buttons.get('header:create-backup').onclick();
    const retried=reload.calls.find(c=>c.url.endsWith('/health/fix')).body.request_id;
    assert.equal(retried,original[0]);assert(!reload.calls.some(c=>c.url.endsWith('/health/attempt')));
    // A 429 on the second POST cannot establish that the first uncertain
    // POST never ran. The receipt may be a replay, not a new publication;
    // preserve the historical label until a current report verifies it.
    assert(reload.get('health-backup-result').textContent.includes('Backup Previously Saved'));
  });
  await test('resolved finding retires its retained repair ID before recurrence',async()=>{
    const issue={...base,findings:[finding({fixes:[action('retry-task:FailedDownloads')]})]};
    const f=fixture({reports:[issue,base,issue],repair:{httpStatus:429,error:'rate limited'}});
    await f.render();
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    const first=f.calls.filter(c=>c.body?.id==='retry-task:FailedDownloads').at(-1).body.request_id;
    await f.click('health-recheck');
    await f.click('health-recheck');
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    const repairs=f.calls.filter(c=>c.body?.id==='retry-task:FailedDownloads');
    assert.equal(repairs.length,2);
    assert.notEqual(repairs[1].body.request_id,first);
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/attempt')).length,2);
  });
  await test('unknown repair ID survives temporarily missing finding',async()=>{
    const issue={...base,findings:[finding({fixes:[action('retry-task:FailedDownloads')]})]};
    let n=0;
    const f=fixture({reports:[issue,base,issue],repair:()=>++n===1?{}:{ok:true,message:'Done'}});
    await f.render();
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    const original=f.calls.find(c=>c.body?.id==='retry-task:FailedDownloads').body.request_id;
    await f.click('health-recheck');await f.click('health-recheck');
    await f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert.equal(f.calls.filter(c=>c.body?.id==='retry-task:FailedDownloads').at(-1).body.request_id,original);
    assert.equal(f.calls.filter(c=>c.url.endsWith('/health/attempt')).length,1);
  });
  await test('repair failure visible after another lane redraws findings',async()=>{
    const held=deferred();
    const issue={...base,findings:[finding({id:'task',fixes:[action('retry-task:ImportCompleted')]}),finding({id:'connection',fixes:[action('retest-client:one')]})]};
    const f=fixture({reports:[issue,issue],repair:id=>id==='retest-client:one'?held.promise:{ok:true,message:'Task done'}});
    await f.render();
    const old=f.buttons.get('findings:retest-client:one');
    const p=old.onclick();
    await f.buttons.get('findings:retry-task:ImportCompleted').onclick();
    const current=f.buttons.get('findings:retest-client:one');
    assert.notEqual(old,current);
    held.resolve({ok:false,message:'Connection still unavailable'});await p;
    assert(current.result.textContent.includes('Connection still unavailable'));
  });
  await test('overlapping report keeps the in-flight repair request ID',async()=>{
    const storage=new Map(),held=deferred();
    const issue={...base,findings:[finding({fixes:[action('retry-task:FailedDownloads')]})]};
    const f=fixture({storage,reports:[issue,base],repair:held.promise});
    await f.render();
    const pending=f.buttons.get('findings:retry-task:FailedDownloads').onclick();
    await new Promise(setImmediate);
    const original=f.calls.find(c=>c.body?.id==='retry-task:FailedDownloads').body.request_id;
    try{
      f.ctx.pageVersion=2;await f.render();
      const saved=JSON.parse(storage.get('romarr-health-attempts-v1'));
      assert(saved.attempts.some(([fixId,requestId])=>
        fixId==='retry-task:FailedDownloads'&&requestId===original));
    }finally{
      held.resolve({ok:true,message:'Done'});await pending;
    }
  });
  await test('advanced backup timeout clears only after a successful recheck',async()=>{
    const held=deferred(),f=fixture({reports:[base,new Error('offline'),base],repair:held.promise,shortDeadline:true});
    await f.render();await f.buttons.get('header:create-backup').onclick();
    assert(f.get('health-backup-result').textContent.includes('Check again before retrying'));
    assert.match(f.get('health-backup-result').innerHTML,/<p class="help health-feedback-hint">Use Check Again before retrying\.<\/p>/);
    await f.click('health-recheck');
    assert(f.get('health-backup-result').textContent.includes('Check again before retrying'));
    assert.match(f.get('health-backup-result').innerHTML,/<p class="help health-feedback-hint">Use Check Again before retrying\.<\/p>/);
    await f.click('health-recheck');
    assert(f.get('health-backup-result').textContent.includes('Unknown'));
    assert(!f.get('health-backup-result').textContent.includes('Check again before retrying'));
    assert(!f.get('health-backup-result').textContent.includes('Use Check Again before retrying.'));
    assert(!f.get('health-inline-backup-result').textContent.includes('Unknown'));
  });
  await test('another tab repair activity does not display an unknown outcome',async()=>{
    const issue={...base,findings:[finding({fixes:[action('retry-task:FailedDownloads')]})]};
    const f=fixture({reports:[{...issue,nonbackup_repair_pending:true,backup_pending:true},issue]});
    await f.render();
    assert(f.buttons.get('header:create-backup').disabled);
    assert(f.buttons.get('findings:retry-task:FailedDownloads').disabled);
    await f.click('health-recheck');
    assert(!f.buttons.get('header:create-backup').disabled);
    assert(!f.buttons.get('findings:retry-task:FailedDownloads').disabled);
    for(const id of ['health-action-result','health-backup-result','health-inline-backup-result'])assert(!f.get(id).textContent.includes('Unknown'));
  });
  await test('replayed backup uses the saved timestamp',async()=>{
    const saved=Date.now()/1000-600,held=deferred();
    const f=fixture({reports:[base,{...base,backup:{exists:true,age_seconds:600}}],repair:held.promise,clock:true});
    await f.render();
    const pending=f.buttons.get('header:create-backup').onclick();
    f.ctx.pageVersion=2;await f.render();
    held.resolve({ok:true,message:'Saved',backup_saved_at:saved});await pending;
    assert.equal(f.get('health-backup-age').textContent,'10 min ago');
    assert.equal(f.get('health-backup-row-age').textContent,'10 min ago');
    const older=deferred(),now=Date.now()/1000;
    const fresh=fixture({clock:true,reports:[base,{...base,backup:{exists:true,age_seconds:120,saved_at:now-120,observed_at:new Date(now*1000).toISOString()},generated_at:new Date(now*1000).toISOString()}],repair:older.promise});
    await fresh.render();const replay=fresh.buttons.get('header:create-backup').onclick();
    fresh.ctx.pageVersion=2;await fresh.render();
    older.resolve({ok:true,message:'Saved',backup_saved_at:now-600,backup_age_seconds:600});await replay;
    assert.equal(fresh.get('health-backup-age').textContent,'2 min ago');
  });
  await test('backup publication orders absence observations independently of mtime',async()=>{
    const now=Date.now()/1000,held=deferred(),deleted=deferred();
    const before={...base,backup:{exists:false,observed_timestamp:now-1}};
    const after={...base,backup:{exists:false,observed_timestamp:now+1}};
    const f=fixture({reports:[before,before,after],repair:()=>held.promise,clock:true});
    await f.render();const pending=f.buttons.get('header:create-backup').onclick();
    f.ctx.pageVersion=2;await f.render();
    assert.equal(f.get('health-backup-age').textContent,'None yet');
    held.resolve({ok:true,message:'Saved',backup_saved_at:now-600,backup_published_at:now,backup_age_seconds:600});
    await pending;
    assert.equal(f.get('health-backup-age').textContent,'10 min ago');
    assert.equal(f.get('health-backup-row-age').textContent,'10 min ago');
    await f.click('health-recheck');
    assert.equal(f.get('health-backup-age').textContent,'None yet');
    assert.equal(f.get('health-backup-row-age').textContent,'None yet');
    const replay=fixture({reports:[before,after],repair:deleted.promise,clock:true});
    await replay.render();const replayed=replay.buttons.get('header:create-backup').onclick();
    replay.ctx.pageVersion=2;await replay.render();
    deleted.resolve({ok:true,message:'Saved',backup_saved_at:now-600,backup_published_at:now,backup_age_seconds:600});
    await replayed;
    assert.equal(replay.get('health-backup-age').textContent,'None yet');
    assert.equal(replay.get('health-backup-row-age').textContent,'None yet');
  });
  await test('failed recheck cannot restore a previously deleted backup receipt',async()=>{
    for(const unavailable of [new Error('offline'),{...base,backup:{exists:null,age_seconds:null,fresh:false}}]){
      const now=Date.now()/1000;
      let calls=0;
      const f=fixture({clock:true,reports:[{...base,backup:{exists:false,observed_timestamp:now+1}},unavailable,base],
        repair:()=>++calls===1?{httpStatus:429,error:'rate limited'}:{ok:true,message:'Saved before deletion',backup_published_at:now,backup_saved_at:now-600,backup_age_seconds:600}});
      await f.render();
      await f.buttons.get('header:create-backup').onclick();
      f.ctx.pageVersion=2;await f.render();
      assert.equal(f.get('health-backup-row-age').textContent,'Unknown');
      await f.buttons.get('header:create-backup').onclick();
      assert.equal(f.get('health-backup-row-age').textContent,'Unknown');
      assert(f.get('health-backup-result').textContent.includes('Backup Previously Saved'));
    }
  });
  await test('busy and unavailable scan guidance is visible',async()=>{
    const f=fixture({doctor:{ok:false,busy:true},revision:{ok:false,cache_state:'unavailable'}});
    await f.render();
    await f.click('run-library-doctor');
    assert(f.get('doctor-out').innerHTML.includes('Wait for the other scan to finish'));
    await f.click('run-rev-upgrades');
    assert(f.get('upgrades-out').innerHTML.includes('use Rescan'));
    assert(!f.get('upgrades-out').innerHTML.includes('Technical Details'));
  });
  await test('busy repair guidance and retained refusal survive Check Again',async()=>{
    const issue={...base,findings:[finding({fixes:[action('retry-task:FailedDownloads')]})]};
    const busy=fixture({reports:[issue,issue],repair:{httpStatus:409,ok:false,busy:true,message:'Busy'}});
    await busy.render();await busy.buttons.get('findings:retry-task:FailedDownloads').onclick();
    assert(busy.buttons.get('findings:retry-task:FailedDownloads').result.innerHTML.includes('use Check Again'));
    const refused=fixture({reports:[issue,base],repair:{httpStatus:409,ok:false,message:'Fixture refusal'}});
    await refused.render();await refused.buttons.get('findings:retry-task:FailedDownloads').onclick();
    await refused.click('health-recheck');
    assert(refused.get('health-action-result').innerHTML.includes('Fixture refusal'));
  });
  await test('unresolved repair survives browser reload without a new request ID',async()=>{
    const storage=new Map();
    const initial=fixture({storage,repair:new Error('lost reply')});
    await initial.render();await initial.buttons.get('header:create-backup').onclick();
    const original=initial.calls.find(c=>c.url.endsWith('/health/fix')).body.request_id;
    assert(storage.size===1);
    const reload=fixture({storage,repair:{ok:true,message:'Replayed',backup_saved_at:Date.now()/1000}});
    await reload.render();await reload.buttons.get('header:create-backup').onclick();
    assert.equal(reload.calls.find(c=>c.url.endsWith('/health/fix')).body.request_id,original);
    assert(!reload.calls.some(c=>c.url.endsWith('/health/attempt')));
    assert.equal(storage.size,0);
  });
  await test('reopening Health preserves an acknowledged backup when report fails',async()=>{
    const now=Date.now()/1000,order=sequence=>({instance:'a'.repeat(32),sequence});
    const first={...base,backup:{exists:false,observed_timestamp:now-1,backup_order:order(1)}};
    const f=fixture({reports:[first,new Error('offline')],repair:{ok:true,message:'Saved',
      backup_saved_at:now-600,backup_published_at:now,backup_age_seconds:600,backup_order:order(2)}});
    await f.render();await f.buttons.get('header:create-backup').onclick();
    assert.equal(f.get('health-backup-row-age').textContent,'10 min ago');
    await f.render();
    assert.equal(f.get('health-backup-row-age').textContent,'Last known: 10 min ago');
  });
  await test('reopening Health cannot revive a legacy deleted backup',async()=>{
    const now=Date.now()/1000;
    const f=fixture({reports:[base,base,new Error('offline')],repair:{ok:true,message:'Saved',
      backup_saved_at:now-600,backup_age_seconds:600}});
    await f.render();await f.buttons.get('header:create-backup').onclick();
    assert.equal(f.get('health-backup-row-age').textContent,'10 min ago');
    await f.click('health-recheck');
    assert.equal(f.get('health-backup-row-age').textContent,'None yet');
    await f.render();
    assert.equal(f.get('health-backup-row-age').textContent,'Unknown');
  });
  await test('duplicate repair buttons are all bound and disabled in flight',async()=>{
    const held=deferred(), report={...base,findings:[
      finding({id:'first',title:'First',fixes:[action('same')]}),
      finding({id:'second',title:'Second',fixes:[action('same')]})]};
    const f=fixture({reports:[report],repair:held.promise});
    await f.render();
    const buttons=f.ctx.document.querySelectorAll('#page [data-fix]').filter(b=>b.dataset.fix==='same');
    assert.equal(buttons.length,2);
    assert(buttons.every(b=>typeof b.onclick==='function'));
    const pending=buttons[0].onclick();
    await new Promise(resolve=>setImmediate(resolve));
    assert(buttons.every(b=>b.disabled));
    held.resolve({ok:true,message:'Done'});await pending;
  });
  await test('backup ordering survives clock rollback and unknown probes',async()=>{
    const now=Date.now()/1000,order=sequence=>({instance:'a'.repeat(32),sequence});
    const first={...base,backup:{exists:false,observed_timestamp:now+600,backup_order:order(1)}};
    const unknown={...base,backup:{exists:null,age_seconds:null}};
    const deleted={...base,backup:{exists:false,observed_timestamp:now-700,backup_order:order(3)}};
    const f=fixture({clock:true,reports:[first,unknown,deleted],repair:{ok:true,message:'Saved',
      backup_saved_at:now-600,backup_published_at:now-500,backup_age_seconds:600,backup_order:order(2)}});
    await f.render();await f.buttons.get('header:create-backup').onclick();
    assert.equal(f.get('health-backup-row-age').textContent,'10 min ago');
    await f.click('health-recheck');
    assert.equal(f.get('health-backup-row-age').textContent,'Last known: 10 min ago');
    f.tick(30000);
    assert(f.get('health-backup-row-age').textContent.startsWith('Last known:'));
    await f.click('health-recheck');
    assert.equal(f.get('health-backup-row-age').textContent,'None yet');
  });
  await test('new backup after server restart is not historical',async()=>{
    const now=Date.now()/1000,old={instance:'a'.repeat(32),sequence:8},fresh={instance:'b'.repeat(32),sequence:1};
    const before={...base,backup:{exists:false,observed_timestamp:now-5,backup_order:old}};
    const after={...base,backup:{exists:true,age_seconds:0,observed_timestamp:now+1,backup_order:{...fresh,sequence:2}}};
    const f=fixture({clock:true,reports:[before,after],repair:{ok:true,message:'Saved',backup_published_at:now,
      backup_saved_at:now,backup_age_seconds:0,backup_order:fresh}});
    await f.render();await f.buttons.get('header:create-backup').onclick();
    assert(f.get('health-backup-result').textContent.includes('Backup Saved'));
    assert(!f.get('health-backup-result').textContent.includes('Backup Previously Saved'));
    const storage=new Map();
    const initial=fixture({storage,reports:[before],repair:new Error('lost reply')});
    await initial.render();await initial.buttons.get('header:create-backup').onclick();
    const replay=fixture({storage,reports:[after,after],repair:{ok:true,message:'Old saved backup',
      backup_published_at:now-100,backup_saved_at:now-100,backup_age_seconds:100,backup_order:old}});
    await replay.render();await replay.buttons.get('header:create-backup').onclick();
    assert(replay.get('health-backup-result').textContent.includes('Backup Previously Saved'));
  });
  await test('unavailable session storage requires explicit repair confirmation',async()=>{
    const prompts=[];
    const denied=fixture({storage:null,confirm:message=>{prompts.push(message);return false;}});
    await denied.render();await denied.buttons.get('header:create-backup').onclick();
    assert(prompts.some(message=>message.includes('cannot save the repair ID')));
    assert(!denied.calls.some(c=>c.url.endsWith('/health/fix')));
    const allowed=fixture({storage:null,confirm:true,repair:{ok:true,message:'Saved',backup_saved_at:Date.now()/1000}});
    await allowed.render();await allowed.buttons.get('header:create-backup').onclick();
    assert(allowed.calls.some(c=>c.url.endsWith('/health/fix')));
  });
  await test('partial duplicate counts are scoped to scanned folders',async()=>{
    for(const [complete,count,label,value] of [[false,0,'Duplicate Groups','Unavailable'],[false,1,'Duplicate Groups','Unavailable'],[true,1,'Duplicate Groups','1']]){
      const f=fixture({doctor:{ok:true,total_files:2,files_checked:2,health_score:100,duplicate_detection_complete:complete,partial:!complete,summary:{duplicate_groups:count,duplicate_reclaimable_bytes:count*100},duplicate_groups:count?[{title:'Example',platform:'psx',count:2,files:['a','b'],reclaimable_bytes:100}]:[]}});
      await f.render();await f.click('run-library-doctor');
      assert(f.get('doctor-out').innerHTML.includes('>'+value+'</b><span>'+label+'</span>'));
      if(!complete)assert(!f.get('doctor-out').innerHTML.includes('Possible duplicate savings'));
    }
  });
  assert.equal(passed,process.argv[2]?1:registered,'unknown or missing test case');
  console.log(passed+' passed');
}
main().catch(e=>{console.error(e);process.exitCode=1;});
