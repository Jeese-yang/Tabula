// Run with: node --experimental-websocket scripts/check-i18n.mjs
// Real React components + mocked HTTP/SSE. Never forwards requests to the backend.
import { createServer } from 'vite'
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'
import { read, utils, write } from 'xlsx'
const verificationDir=path.resolve(process.env.TABULA_TEST_DIR || 'verification')
const out=path.join(verificationDir,'i18n');fs.mkdirSync(out,{recursive:true})
process.env.BACKEND_PORT = '38471'  // Keep the mocked API independent of local deployment settings.
const server=await createServer({
 optimizeDeps:{entries:['index.html','scripts/i18n-fixture.html']},
 server:{port:3191,strictPort:true,host:'127.0.0.1',watch:{ignored:['**/verification/**']}},
});await server.listen()
const browser=spawn('C:/Program Files/Google/Chrome/Application/chrome.exe',[
 '--headless=new','--use-angle=swiftshader','--enable-unsafe-swiftshader','--disable-extensions','--no-first-run','--no-default-browser-check','--remote-debugging-port=9391',
 '--remote-allow-origins=*',`--user-data-dir=${path.join(verificationDir,'browser-profile')}`,'about:blank'
],{stdio:'ignore',windowsHide:true})
const sleep=(ms)=>new Promise(r=>setTimeout(r,ms))
let socket, id=0, lang='zh', scenario='ok', putHistory=[], checks=0, backendAvailable=true, shuttingDown=false
let legacyMiningHistory
let rejectSettingsSave=false, settingsUnavailable=false
let settingsRestartContract=false
let lastSettingsWrite
let analysisScoreType='float'
let modelThreshold=0.8
let bootId='fixture-boot-a', settingsRevision=0
let healthLanguage
let healthReads=0, settingsReads=0
let predictReads=0, predictCanForce=true, predictNeedsForce=true
let extraModelCount=0
const pending=new Map()
async function check(name, fn){await fn();checks++;console.log('PASS '+name)}
function send(method,params={}){return new Promise((resolve,reject)=>{const n=++id;const timer=setTimeout(()=>{pending.delete(n);reject(Error('CDP timeout: '+method))},15000);pending.set(n,{resolve:(r)=>{clearTimeout(timer);resolve(r)},reject:(e)=>{clearTimeout(timer);reject(e)}});socket.send(JSON.stringify({id:n,method,params}))})}
const probe = { base_url:'https://example.test', model:'fixture', key:'****' }
function setting(group,key,zh,en,props={}){
 return {group,key,label:lang==='en'?en:zh,desc:'',type:'str',default:'',value:'',is_set:true,
  is_default:true,invalid:false,required:false,advanced:false,apply:'live',min:null,max:null,unit:'',...props}
}
function snapshot(){return {ready:true,missing_required:[],app_lang:lang,revision:settingsRevision,features:{vision:true,sandbox:true},env_file_exists:true,groups:[
 {id:'local',label:lang==='en'?'Local':'本机',desc:'',items:[{key:'APP_LANG',group:'local',label:lang==='en'?'Application language':'应用语言',desc:lang==='en'?'Restart required':'需要重启',type:'enum',default:'zh',value:lang,is_set:true,invalid:false,required:false,advanced:false,apply:'rebuild',min:null,max:null,unit:'',options:['zh','en'],option_labels:{zh:'中文',en:'English'}}]},
 {id:'model',label:lang==='en'?'Chat model':'对话模型',desc:'',items:[
  setting('model','BASE_URL','接口地址','API base URL',{
   value:probe.base_url,required:true,desc:lang==='en'?'Fixture instructions for the API endpoint.':'示例接口地址说明',
  }),
  setting('model','MODEL_NAME','模型名','Model name',{value:probe.model,required:true}),
  setting('model','API_KEY','API Key','API Key',{type:'secret',value:probe.key,required:true}),
 ]},
 {id:'vision',label:lang==='en'?'Vision model':'视觉模型',desc:'',items:[
  setting('vision','VISION_BASE_URL','接口地址','API base URL',{value:probe.base_url}),
  setting('vision','VISION_MODEL_NAME','模型名','Model name',{value:probe.model}),
  setting('vision','VISION_API_KEY','API Key','API Key',{type:'secret',value:probe.key}),
 ]},
 {id:'services',label:lang==='en'?'Cloud services':'云服务',desc:'',items:[
  setting('services','DAYTONA_API_KEY','Daytona API Key','Daytona API Key',{type:'secret',value:probe.key,required:true}),
  setting('services','TAVILY_API_KEY','Tavily API Key','Tavily API Key',{type:'secret',is_set:false}),
 ]},
 {id:'analysis',label:lang==='en'?'Data analysis':'数据分析',desc:'',items:[
  setting('analysis','REVIEW_PASS_SCORE','交付评审通过分','Delivery review passing score',{type:analysisScoreType,min:1,max:10,default:9,value:9,is_set:false}),
  setting('analysis','MAX_REVIEW_RETRY','评审重试次数','Review retries',{type:'int',min:0,max:5,default:1,value:1,is_set:false}),
 ]},
 {id:'mining',label:lang==='en'?'Model training':'模型训练',desc:lang==='en'?'Fixture training options.':'示例训练选项。',items:[
  setting('mining','MINING_PASS_THRESHOLD','达标线','Success threshold',{
   type:'float',min:0,max:1,default:0.8,value:modelThreshold,is_set:modelThreshold!==0.8,is_default:modelThreshold===0.8,
  }),
  setting('mining','MINING_PASS_METRIC','分类达标指标','Classification success metric',{
   type:'enum',options:['f1_macro','recall_macro','accuracy'],default:'f1_macro',value:'f1_macro',is_set:false,
   option_labels:lang==='en'
    ? {f1_macro:'Macro F1',recall_macro:'Macro recall',accuracy:'Accuracy'}
    : {f1_macro:'宏平均 F1',recall_macro:'宏平均召回率',accuracy:'准确率'},
  }),
 ]},
]}}
function sse(){
 const mining=scenario.startsWith('mining-')
 const threadId=mining?'test-mining':'test-analysis'
 const events=[['metadata',{thread_id:threadId}],['route_decision',{intent:mining?'mining':'analysis'}]]
 if(!mining)events.push(['visual_review',{stage:'viz_chart_06',result:{review_status:scenario==='future'?'future':'unavailable',passed:true,score:scenario==='future'?9:0,issues:['销售额 / 华东']}}])
 if(scenario==='recovered')events.push(['error',{type:'error',message:"'statistical_analysis' execution failed"}],['progress',{message:'Retry succeeded'}])
 if(mining && scenario!=='mining-interrupted')events.push(['error',{type:'error',message:'Training code review failed'}])
 if(scenario==='route-error'||scenario==='mining-route-error')events.push(['error',{error:'Route terminated'}])
 if(scenario==='mining-interrupted')events.push(['interrupt',{kind:'missing_target',thread_id:threadId,question:'Choose a column'}])
 if(scenario!=='cut')events.push(['done',{thread_id:threadId}])
 return events.map(([event,data])=>`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('')}
const serverFixture = {
 name:'filesystem',transport:'stdio',command:'fixture',enabled:true,status:'degraded',
 reason:'The backend supplied this verification detail.',tools_total:2,tools_ok:1,tools_write:1,
 credentials:[],last_probe:{ok:true,at:'2026-11-18'},verifying:false,
 tools:[{name:'list_files',description:'Lists files in 华东',risk:'read',trial:{tried:true,ok:true,latency_ms:12}}],
 activation_problems:[],skill_md:'# Example server guide',
}
const lessonTitle='先验证销售额口径'
const lessonNode={
 id:'pat_fixture',type:'pattern',label:lessonTitle,kind:'practice',intent:'analysis',decision_point:'review',
 status:'active',scope:'global',weight:2,instances:1,hit_count:1,relapse_count:0,effect:null,
 skills:[],text_source:'llm',updated_at:'2026-11-18',
}
const decisionNode={id:'fixture_review',type:'decision_point',label:'复核汇总数据'}
const lessonGraph={
 nodes:[lessonNode,decisionNode],
 edges:[{source:lessonNode.id,target:decisionNode.id,type:'applies_at'}],
 stats:{patterns:1,events:1,by_kind:{practice:1},by_status:{active:1},by_intent:{analysis:1},shown:{patterns:1,nodes:2,edges:1}},
}
const lessonDetail={
 pattern:{...lessonNode,title:lessonTitle,intent_label:'分析工作流原文',decision_point_label:decisionNode.label,
  rule:'按地区汇总销售额。',why:'原始原因。',instead:'原始建议。',version:1,stats:{count:2,instances:1,hit_count:1,relapse_count:0}},
 versions:[],relations:lessonGraph.edges,feedback:{hit:1,relapse:0},manual_status:null,
 instances_total:1,instances:[{event_id:'fixture',thread_id:'source',created_at:'2026-11-18',
  lesson:'保留原始记录。',skill:'',count:2,outcome:null,user_raw:'请核对本月销售额。',columns:['销售额'],stage:'原始阶段'}],
}
async function mock(params){const {requestId,request}=params,url=new URL(request.url);let body={},status=200,contentType='application/json'
 if(url.pathname==='/health' && request.method==='GET'){
  healthReads++
  if(!backendAvailable){status=503;body={error:'offline'}}
  else body={status:'ok',boot_id:bootId,settings_revision:settingsRevision,app_lang:healthLanguage ?? lang,settings_ready:true,missing_required:[]}
 }else if(url.pathname==='/settings') {
  if(request.method==='GET')settingsReads++
  if(!backendAvailable || settingsUnavailable){status=503;body={error:'offline'}}
  else if(request.method==='PUT'){
   const values=JSON.parse(request.postData).values
   lastSettingsWrite=values
   if(rejectSettingsSave){
    status=422
    body={error:'Invalid settings',errors:{BASE_URL:'Invalid URL',MAX_REVIEW_RETRY:'Review retries must be at least 0'}}
   }
   else {
    const languageChanged=Boolean(values.APP_LANG && values.APP_LANG!==lang)
    if(values.APP_LANG)lang=values.APP_LANG
    settingsRevision++
    body={ok:true,changed:Object.keys(values),rebuilt:true,dropped_interrupts:0,settings:snapshot()}
    if(settingsRestartContract)body.restart_required=languageChanged
   }
  }
  else body=snapshot()
 }else if(url.pathname==='/settings/test/llm'){
  body={ok:false,code:'fixture',message:lang==='en'?'Fixture connection result.':'示例连接结果。',steps:[
   {name:'request',label:lang==='en'?'Model request':'模型请求',ok:false,code:'fixture',message:lang==='en'?'Fixture model response.':'示例模型响应。'},
  ]}
 }else if(url.pathname==='/predict'){
  predictReads++
  body=predictNeedsForce && predictReads===1
   ? {error:'Validation failed',validation_message:predictCanForce?'Too many unseen categories':'Missing required column: sales',
      can_force:predictCanForce,model_id:'model-1'}
   : {thread_id:'test-predict',model_id:'model-1',target_column:'sales',task:'regression',n_rows:1,
      result_url:'/output/test-predict/predict/result.xlsx',sheet_name:'Prediction_sales',
      result_sheets:[{name:'Prediction_sales',rows:1,cols:2}],distribution:{},note:'Fixture result.',
      warnings:[],preview:[Object.fromEntries(Array.from({length:10},(_,i)=>[
       `wide_preview_column_${i}`,`Prediction value in column ${i}`,
      ]))],forced:predictNeedsForce}
 }else if(url.pathname==='/route'){if(scenario==='expired'){status=409;body={error:'expired'}}else {body=sse();contentType='text/event-stream'}}
 else if(url.pathname.startsWith('/analysis/report/')){if(scenario==='report-fail'){status=404;body={error:'not found'}}else body={report:scenario==='report-empty'?'':'# 销售额\n华东 / 东北',charts:[]}}
  else if(url.pathname==='/mining/model/test-mining'){
   if(scenario==='mining-missing')status=404
   else body={report:'# Delivered model',metrics:scenario==='mining-no-metrics'?{}:{r2:0.39},artifacts:['/output/test-mining/model/metrics.json']}
  }
 else if(url.pathname.startsWith('/history/')&&request.method==='PUT'){putHistory.push(JSON.parse(request.postData));body={ok:true}}
  else if(url.pathname==='/history'){body={items:(legacyMiningHistory??putHistory.slice(-1)).map(({messages,...header})=>header)}}
  else if(url.pathname.startsWith('/history/')){body=(legacyMiningHistory??putHistory).findLast(h=>url.pathname.endsWith(h.threadId))??{}}
 else if(url.pathname==='/changelog'){body={items:[]}}
 else if(url.pathname==='/models'){body={models:[
  {model_id:'model-1',target_column:'是否退货',model_kind:'random_forest',task_type:'binary_cls',usability:'marginal',required_columns:['销售额','地区'],metrics:{test_f1_macro:0.75},created_at:'2026-11-18'},
  {model_id:'model-2',target_column:'销售额',model_kind:'可用',task_type:'regression',usability:'usable',required_columns:[],metrics:{test_r2:0.9},created_at:'2026-11-18'},
  ...Array.from({length:extraModelCount},(_,i)=>({
   model_id:`fixture-model-${i}`,target_column:`A long prediction target for model ${i}`,
   model_kind:'random_forest',task_type:'regression',usability:'usable',
   required_columns:['sales','region','product','business unit','customer segment'],
   metrics:{test_r2:0.9},created_at:'2026-11-18',
  })),
 ]}}
 else if(url.pathname==='/viz-skills'){body={bases:[
  {name:'viz_bars',label:'Sales by region',kind:'single',has_md:true,chart_types:['bar_chart'],lineage:['viz_bars_v2']},
  {name:'viz_combo',label:'目标达成情况',kind:'overlay',has_md:true,chart_types:['bar_line'],lineage:[]},
  ...Array.from({length:10},(_,i)=>({name:`viz_single_${i}`,kind:'single',has_md:true,chart_types:[],lineage:[]})),
  ...Array.from({length:2},(_,i)=>({name:`viz_overlay_${i}`,kind:'overlay',has_md:true,chart_types:[],lineage:[]})),
 ],skills_dir:'C:/fixture'}}
 else if(url.pathname==='/mcp-servers' && request.method==='POST'){body={ok:true,added:[{name:'filesystem',replaced:true,placeholders:['FIXTURE_TOKEN']}],failed:[]}}
 else if(url.pathname==='/mcp-servers'){body={servers:[serverFixture]}}
 else if(url.pathname==='/mcp-servers/filesystem'){body=serverFixture}
 else if(url.pathname==='/mcp-servers/filesystem/verify'){
  contentType='text/event-stream'
  body=[
   ['mcp_step',{step:'list_tools',status:'done',message:'The backend listed two tools.'}],
   ['mcp_verified',{status:'degraded',reason:serverFixture.reason,tools_ok:1,tools_failed:0,tools_skipped:1}],
   ['done',{}],
  ].map(([event,data])=>`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('')
 }
 else if(url.pathname==='/general/memories'){body={enabled:true,items:[
  {id:1,kind:'experience',source:'auto',server:'filesystem',content:'分析文件保存在华东目录',created_at:1794960000,last_used_at:1794960000,uses:2},
 ]}}
 else if(url.pathname==='/lessons/graph'){body=lessonGraph}
 else if(url.pathname==='/lessons/pattern/pat_fixture'){body=lessonDetail}
 else if(url.pathname==='/lessons/rebuild'){body={state:'idle'}}
 const text=typeof body==='string'?body:JSON.stringify(body)
 await send('Fetch.fulfillRequest',{requestId,responseCode:status,responseHeaders:[{name:'Content-Type',value:contentType},{name:'Access-Control-Allow-Origin',value:'*'},{name:'Access-Control-Allow-Methods',value:'GET, PUT, POST, OPTIONS'},{name:'Access-Control-Allow-Headers',value:'Content-Type'}],body:Buffer.from(text).toString('base64')})
}
async function evaluate(expression){const r=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw Error(r.exceptionDetails.text+JSON.stringify(r.exceptionDetails.exception));return r.result.value}
async function waitFor(expression){for(let i=0;i<100;i++){if(await evaluate(expression))return;await sleep(100)}throw Error('Timed out: '+expression)}
async function navigate(url){await send('Page.navigate',{url});await sleep(300)}
async function shot(name){const r=await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});fs.writeFileSync(path.join(out,name+'.png'),Buffer.from(r.data,'base64'))}
function installSettingsClock(){
 const setTimeout=window.setTimeout.bind(window)
 const clearTimeout=window.clearTimeout.bind(window)
 const timers=new Map()
 let scheduled=0
 let hidden=false
 Object.defineProperties(document,{
  hidden:{get:()=>hidden},
  visibilityState:{get:()=>hidden?'hidden':'visible'},
 })
 // Control only heartbeat timers so network and React continue using real time.
 window.setTimeout=(run,delay,...args)=>{
  if(delay!==30000 && delay!==5000)return setTimeout(run,delay,...args)
  const timerId=-(++scheduled)
  timers.set(timerId,{delay,run:()=>run(...args)})
  return timerId
 }
 window.clearTimeout=timerId=>{
  if(!timers.delete(timerId))clearTimeout(timerId)
 }
 window.__settingsClock={
  get scheduled(){return scheduled},
  delays:()=>[...timers.values()].map(timer=>timer.delay),
  tick(delay){
   for(const [id,timer] of timers){
    if(timer.delay!==delay)continue
    timers.delete(id)
    timer.run()
    return true
   }
   return false
  },
  setHidden(next){
   hidden=next
   document.dispatchEvent(new Event('visibilitychange'))
  },
 }
}
async function checkSettingsHeartbeat(){
 const script=await send('Page.addScriptToEvaluateOnNewDocument',{
  source:`if(new URLSearchParams(location.search).has('settings-heartbeat'))(${installSettingsClock.toString()})()`,
 })
 const focus='window.dispatchEvent(new Event("focus"))'
 const tick=delay=>`window.__settingsClock.tick(${delay})`
 async function expectProbe(trigger,nextDelay,settingsDelta){
  const priorHealth=healthReads
  const priorSettings=settingsReads
  const scheduled=await evaluate('window.__settingsClock.scheduled')
  assert(await evaluate(trigger),trigger)
  await waitFor(`window.__settingsClock.scheduled > ${scheduled}`)
  assert.deepEqual(await evaluate('window.__settingsClock.delays()'),[nextDelay])
  assert.equal(healthReads-priorHealth,1)
  assert.equal(settingsReads-priorSettings,settingsDelta)
 }
 try {
  await check('startup loads a full settings snapshot and schedules the online heartbeat',async()=>{
   const start=settingsReads
   await navigate('http://127.0.0.1:3191/?settings-heartbeat')
   await waitFor('!!document.querySelector(".welcome") && window.__settingsClock.delays().includes(30000)')
   assert.equal(settingsReads-start,1)
  })
  await check('the online heartbeat reloads settings only when the revision changes',async()=>{
   await expectProbe(tick(30000),30000,0)
   settingsRevision++
   await expectProbe(tick(30000),30000,1)
  })
  await check('a failed snapshot reload is retried on the next healthy heartbeat',async()=>{
   settingsRevision++
   settingsUnavailable=true
   await expectProbe(tick(30000),30000,1)
   settingsUnavailable=false
   await expectProbe(tick(30000),30000,1)
   await expectProbe(tick(30000),30000,0)
  })
  await check('window focus notices a backend language change immediately',async()=>{
   lang='en'
   await expectProbe(focus,30000,1)
   assert.equal(await evaluate('document.documentElement.lang'),'en')
  })
  await check('hidden pages pause heartbeat and visibility resumes it with the new boot ID',async()=>{
   const beforeHidden=healthReads
   await evaluate('window.__settingsClock.setHidden(true)')
   assert.deepEqual(await evaluate('window.__settingsClock.delays()'),[])
   await evaluate(focus)
   await sleep(150)
   assert.equal(healthReads,beforeHidden)
   bootId='fixture-boot-b'
   await expectProbe('(window.__settingsClock.setHidden(false),true)',30000,1)
  })
  await check('offline heartbeat retries in five seconds and recovery reloads unchanged settings',async()=>{
   backendAvailable=false
   await expectProbe(tick(30000),5000,0)
   assert(await evaluate(visible('.language-connection')))
   assert.equal(await evaluate('document.documentElement.lang'),'en')
   backendAvailable=true
   await expectProbe(tick(5000),30000,1)
   assert.equal(await evaluate(visible('.language-connection')),false)
  })
  await check('a backend language change updates the open settings form without losing drafts',async()=>{
   const beforeOpen=settingsReads
   await evaluate('window.__triggerView("settings")')
   await waitFor(visible('#st-BASE_URL'))
   assert.equal(settingsReads-beforeOpen,1)
   await changeSettingsFields({BASE_URL:'https://draft.test'})
   lang='zh'
   await expectProbe(focus,30000,1)
   assert.equal(await evaluate('document.documentElement.lang'),'zh-CN')
   assert.equal(await evaluate('document.getElementById("st-BASE_URL-desc").textContent'),'示例接口地址说明')
   assert.equal(await evaluate('document.getElementById("st-BASE_URL").value'),'https://draft.test')
  })
  await check('heartbeat reuses the settings snapshot from a successful save',async()=>{
   await evaluate('document.querySelector(".st-foot .btn-primary").click()')
   await waitFor(visible('.composer-input'))
   await expectProbe(focus,30000,0)
  })
 } finally {
  backendAvailable=true
  settingsUnavailable=false
  await send('Page.removeScriptToEvaluateOnNewDocument',{identifier:script.identifier})
 }
}
function installBackendRestartFixture(){
 if(!new URLSearchParams(location.search).has('backend-restart'))return
 window.chrome ??= {}
 window.chrome.webview = {addEventListener(){},removeEventListener(){},postMessage(){}}
 const fixture=window.__restartFixture={calls:0,status:'running',errorCode:'',error:''}
 window.PaneControlBridge={
  RestartBackend(){
   fixture.calls++
   fixture.status='restarting'
   fixture.errorCode=''
   fixture.error=''
   return 'OK|'
  },
  GetBackendStatus(){
   return JSON.stringify({status:fixture.status,error:fixture.error,error_code:fixture.errorCode})
  },
 }
}
async function checkBackendRestart(){
 const {identifier}=await send('Page.addScriptToEvaluateOnNewDocument',{
  source:`(${installBackendRestartFixture.toString()})()`,
 })
 const saveButton='.st-foot .btn-primary:not(:disabled)'
 const restartButton='.language-connection button:not(:disabled)'
 const click=selector=>evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`)
 const calls=()=>evaluate('window.__restartFixture.calls')
 const setHostRunning=()=>evaluate('window.__restartFixture.status="running"')
 const focus='window.dispatchEvent(new Event("focus"))'
 async function waitForHealthRead(previous){
  for(let i=0;i<100 && healthReads===previous;i++)await sleep(100)
  assert(healthReads>previous,'Expected another GET /health')
 }
 try {
  lang='zh'
  bootId='fixture-restart-original'
  settingsRestartContract=true
  await navigate('http://127.0.0.1:3191/?backend-restart')
  await waitFor(visible('.welcome'))
  await evaluate('window.__triggerView("settings")')
  await waitFor(visible('#st-BASE_URL'))
  await check('a settings save with restart_required false applies without restarting the native backend',async()=>{
   await changeSettingsFields({BASE_URL:'https://updated.fixture.test'})
   await waitFor(visible(saveButton))
   await click(saveButton)
   await waitFor(visible('.composer-input'))
   assert.equal(await calls(),0)
  })
  await check('a backend that is still starting shows a startup banner without a restart button',async()=>{
   backendAvailable=false
   await evaluate('window.__restartFixture.status="starting"')
   await evaluate(focus)
   await waitFor('document.querySelector(".language-connection")?.textContent === "正在启动后端…"')
   assert.equal(await evaluate(visible(restartButton)),false)
   assert.equal(await calls(),0)
   backendAvailable=true
   await setHostRunning()
   await evaluate(focus)
   await waitFor(`!${visible('.language-connection')}`)
  })
  await check('Chinese offline banner offers restart without invoking the native command',async()=>{
   backendAvailable=false
   await evaluate(focus)
   await waitFor(visible(restartButton))
   assert.equal(await evaluate(`document.querySelector(${JSON.stringify(restartButton)}).textContent.trim()`),'重启后端')
   assert.equal(await calls(),0)
   backendAvailable=true
   await evaluate(focus)
   await waitFor(`!${visible('.language-connection')}`)
  })
  await evaluate('window.__triggerView("settings")')
  await waitFor(visible('.st-language-options button'))
  await click('.st-language-options button:nth-child(2)')
  await check('language save automatically requests a restart and shows the existing language while the backend restarts',async()=>{
   await waitFor(visible(saveButton))
   await click(saveButton)
   await waitFor('window.__restartFixture.calls === 1')
   await waitFor('document.body.innerText.includes("正在重启后端")')
   assert.equal(await evaluate('document.documentElement.lang'),'zh-CN')
  })
  await check('the restart waits for a new boot, the saved language, and a fresh settings snapshot',async()=>{
   const healthBeforeRestartReady=healthReads
   await setHostRunning()
   await waitForHealthRead(healthBeforeRestartReady)
   assert.equal(await evaluate('document.documentElement.lang'),'zh-CN')
   assert(await evaluate(visible('.settings-pane')))

   healthLanguage='zh'
   bootId='fixture-restart-new'
   await waitForHealthRead(healthReads)
   assert.equal(await evaluate('document.documentElement.lang'),'zh-CN')

   settingsUnavailable=true
   healthLanguage=undefined
   const settingsBeforeBoot=settingsReads
   for(let i=0;i<100 && settingsReads===settingsBeforeBoot;i++)await sleep(100)
   assert(settingsReads>settingsBeforeBoot,'Expected GET /settings after the new boot')
   assert.equal(await evaluate('document.documentElement.lang'),'zh-CN')
   settingsUnavailable=false
   await waitFor(`document.documentElement.lang === "en" && ${visible('.composer-input')}`)
   assert.equal(await calls(),1)
  })
  await check('English offline banner offers restart without invoking the native command',async()=>{
   backendAvailable=false
   await evaluate(focus)
   await waitFor(visible(restartButton))
   assert.equal(await evaluate(`document.querySelector(${JSON.stringify(restartButton)}).textContent.trim()`),'Restart backend')
   assert.equal(await calls(),1)
  })
  await check('manual restart reports native failure in English and remains retryable',async()=>{
   await click(restartButton)
   await waitFor('window.__restartFixture.calls === 2 && document.body.innerText.includes("Restarting backend")')
   await evaluate(`Object.assign(window.__restartFixture,{
    status:'failed',errorCode:'backend_not_found',error:'模拟的宿主错误'
   })`)
   await waitFor(visible(restartButton))
   const text=await evaluate('document.querySelector(".language-connection").textContent')
   assert.match(text,/backend/i)
   assert.doesNotMatch(text,/正在重启|模拟的宿主错误|backend_not_found/)
   assert.equal(await calls(),2)
  })
  await check('retrying from the offline banner reconnects after the native backend starts',async()=>{
   await click(restartButton)
   await waitFor('window.__restartFixture.calls === 3')
   bootId='fixture-restart-recovered'
   backendAvailable=true
   await setHostRunning()
   await waitFor(`!${visible('.language-connection')}`)
   assert.equal(await evaluate('document.documentElement.lang'),'en')
  })
 } finally {
  backendAvailable=true
  settingsUnavailable=false
  healthLanguage=undefined
  settingsRestartContract=false
  await send('Page.removeScriptToEvaluateOnNewDocument',{identifier})
 }
}
function workbookFixture(sheets,bookType='xlsx'){
 const wb=utils.book_new()
 for(const [name,value] of sheets){
  utils.book_append_sheet(wb,utils.aoa_to_sheet([['sales'],[value]]),name)
 }
 return write(wb,{type:'base64',bookType})
}
function installWorkbookFixture(workbooks,probes){
 const source=new URLSearchParams(location.search).get('sheet-source')
 if(!source)return
 const fixture=window.__sheetFixture={
  requests:[],exports:[],inserts:[],activeWorkbookId:'fixture-book',filePicks:0,
  cancelFilePick:false,insertFailure:false,
 }
 localStorage.setItem('analysis-agent.probe-pass.v1',JSON.stringify(probes))
 const fetch=window.fetch.bind(window)
 window.fetch=(input,init)=>{
  const path=new URL(input,location.origin).pathname
  const data=init?.body
  if((path==='/route' || path==='/predict') && data instanceof FormData){
   fixture.requests.push({
    path,file:data.get('file'),modelId:data.get('model_id'),force:data.get('force'),
   })
  }
  return fetch(input,init)
 }
 fixture.attach=(selector,workbook='multi',filename='uploaded.xlsx')=>{
  const input=document.querySelector(selector)
  const files=new DataTransfer()
  const bytes=Uint8Array.from(atob(workbooks[workbook]),char=>char.charCodeAt(0))
  files.items.add(new File([bytes],filename,{
   type:filename.endsWith('.xls')?'application/vnd.ms-excel':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  }))
  input.files=files.files
  input.dispatchEvent(new Event('change',{bubbles:true}))
 }
 if(source!=='active' && source!=='legacy-host')return
 window.chrome.webview={addEventListener(){}}
 const activeName=()=>fixture.activeWorkbookId==='fixture-book'?'active.xlsx':'other.xlsx'
 const list=()=>`OK|${JSON.stringify({
  name:activeName(),workbookId:fixture.activeWorkbookId,sheets:['January','February'],activeSheet:'January',
 })}`
 const exportSheet=(workbookId,sheetName)=>{
  if(workbookId!==fixture.activeWorkbookId)return 'ERR|wrong workbook'
  fixture.exports.push(sheetName)
  return `OK|${sheetName}.xlsx|${workbooks[sheetName]}`
 }
 window.PaneControlBridge={
  GetActiveWorkbookName:activeName,
  GetActiveWorkbookWorksheets:list,
  ExportActiveWorkbookWorksheet:exportSheet,
  InsertWorkbookSheets:url=>{
   fixture.inserts.push({url,workbookId:fixture.activeWorkbookId,method:'current'})
   return 'OK|Prediction_sales'
  },
 }
 if(source==='active'){
  window.PaneControlBridge.PickPredictionWorkbook=()=>{
   fixture.filePicks++
   if(fixture.cancelFilePick)return 'CANCEL|'
   return `OK|${JSON.stringify({
    name:'original-source.xlsx',workbookId:'fixture-upload',base64:workbooks.multi,
   })}`
  }
  window.PaneControlBridge.InsertPredictionWorkbookSheets=(url,workbookId)=>{
   fixture.inserts.push({url,workbookId,method:'targeted'})
   return fixture.insertFailure?'ERR|Original workbook is read-only':'OK|Prediction_sales'
  }
 }else{
  // A WebView2 sync host object can throw when asked for an omitted member.
  for(const name of ['PickPredictionWorkbook','InsertPredictionWorkbookSheets']){
   Object.defineProperty(window.PaneControlBridge,name,{
    get(){throw Error(`Unknown host member: ${name}`)},
   })
  }
 }
}
async function checkWorkbookSources(){
 const savedProbe=await evaluate('localStorage.getItem("analysis-agent.probe-pass.v1")')
 const savedHistory=putHistory.slice()
 const sheets=[['January',19],['February',26]]
 const workbooks={multi:workbookFixture(sheets),legacy:workbookFixture(sheets,'biff8')}
 for(const entry of sheets)workbooks[entry[0]]=workbookFixture([entry])
 const script=await send('Page.addScriptToEvaluateOnNewDocument',{
  source:`(${installWorkbookFixture.toString()})(${JSON.stringify(workbooks)},${JSON.stringify({llm:probe,vision:probe})})`,
 })
 const url=source=>`http://127.0.0.1:3191/?sheet-source=${source}`
 const picker='.sheet-picker'
 const composerFile='.composer input[type=file]'
 const chosenFile='.composer .file-chip .name'
 const workbookButton='.attach-menu .am-item:first-child'
 const predictionUrl='http://127.0.0.1:38471/output/test-predict/predict/result.xlsx'
 const click=selector=>evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`)
 const openActive=async()=>{
  await click('.attach-menu > button')
  await waitFor(visible(workbookButton))
  await click(workbookButton)
  await waitFor(visible(picker))
 }
 const chooseSheet=async name=>{
  await waitFor(visible(`${picker} select`))
  assert.deepEqual(await evaluate(`[...document.querySelector('${picker} select').options].map(option=>option.value).filter(Boolean)`),
   sheets.map(([sheet])=>sheet))
  await evaluate(`(() => {
   const select=document.querySelector('${picker} select')
   select.value=${JSON.stringify(name)}
   select.dispatchEvent(new Event('change',{bubbles:true}))
  })()`)
  await click(`${picker} button[type=submit]`)
 }
 const assertSentWorkbook=async (index,sheet,value)=>{
  const file=await evaluate(`(async()=> {
   const file=window.__sheetFixture.requests[${index}]?.file
   return file && {name:file.name,bytes:Array.from(new Uint8Array(await file.arrayBuffer()))}
  })()`)
  assert(file,'expected a workbook in the multipart request')
  assert.match(file.name,/\.xlsx$/i)
  const wb=read(Buffer.from(file.bytes))
  assert.deepEqual(wb.SheetNames,[sheet])
  assert.equal(wb.Sheets[sheet].A2.v,value)
 }
 const openChat=async source=>{
  await navigate(url(source))
  await waitFor('typeof window.__triggerView === "function" && !!document.querySelector(".welcome")')
  await evaluate('window.__triggerView("chat")')
  await waitFor(visible('.composer-input'))
 }
 const openModels=async (source,pickModel=true)=>{
  predictReads=0
  await navigate(url(source))
  await waitFor('typeof window.__triggerView === "function" && !!document.querySelector(".welcome")')
  await evaluate('window.__triggerView("models")')
  await waitFor(visible('.dm-card-main'))
  if(pickModel){
   await click('.dm-card-main')
   await waitFor(visible('.dm-predict'))
  }
 }
 const startPrediction=async()=>{
  await waitFor('!!document.querySelector(".dm-predict .btn-primary:not(:disabled)")')
  await click('.dm-predict .btn-primary')
 }
 const clickModelSource=pattern=>evaluate(`[...document.querySelectorAll('.dm-predict button')]
  .find(button=>${pattern}.test(button.textContent.trim())).click()`)
 const chooseNativeUpload=async(sheet='February')=>{
  await clickModelSource(/^(?:Choose|Change)(?: a| another)? (?:sheet|workbook|file)/i)
  await chooseSheet(sheet)
 }
 const assertInsertion=async (method,workbookId)=>assert.deepEqual(
  await evaluate('window.__sheetFixture.inserts'),
  [{url:predictionUrl,workbookId,method}],
 )
 const resize=width=>send('Emulation.setDeviceMetricsOverride',{width,height:1300,deviceScaleFactor:1,mobile:false})
 const measureModelLayout=()=>evaluate(`(() => {
  const models=document.querySelector('.dm-models').getBoundingClientRect()
  const workbench=document.querySelector('.dm-workbench').getBoundingClientRect()
  const cards=[...document.querySelectorAll('.dm-list .dm-card')].map(card=>card.getBoundingClientRect())
  const scroller=document.querySelector('.dm-scroll')
  const preview=document.querySelector('.dm-result .pv-wrap')
  return {
   models:{x:models.x,y:models.y,right:models.right},
   workbench:{x:workbench.x,y:workbench.y},
   cardWidths:cards.map(card=>card.width),
   columns:new Set(cards.map(card=>Math.round(card.x))).size,
   overflow:scroller.scrollWidth-scroller.clientWidth,
   previewOverflow:preview ? preview.scrollWidth-preview.clientWidth : 0,
  }
 })()`)
 try {
  lang='en'
  await check('chat cancels a multi-sheet workbook selection without exporting or uploading',async()=>{
   await openChat('active')
   await openActive()
   assert(await evaluate('document.querySelector(".composer .send-btn").disabled'))
   await click(`${picker} button[type=button]`)
   await waitFor(`!${visible(picker)}`)
   assert.equal(await evaluate(visible(chosenFile)),false)
   assert.deepEqual(await evaluate('[window.__sheetFixture.exports,window.__sheetFixture.requests]'),[[],[]])
  })
  await check('chat sends only the chosen active-workbook sheet to /route',async()=>{
   await openActive()
   await chooseSheet('February')
   await waitFor(visible(chosenFile))
   await click('.composer .send-btn')
   await waitFor('window.__sheetFixture.requests.length === 1')
   assert.equal(await evaluate('window.__sheetFixture.requests[0].path'),'/route')
   assert.deepEqual(await evaluate('window.__sheetFixture.exports'),['February'])
   await assertSentWorkbook(0,'February',26)
   await waitFor(visible('.report-md'))
  })
  for(const [book,ext] of [['multi','xlsx'],['legacy','xls']]){
   await check(`browser chat uploads the chosen sheet from a local .${ext} workbook as .xlsx`,async()=>{
    await openChat('upload')
    await evaluate(`window.__sheetFixture.attach(${JSON.stringify(composerFile)},'${book}','uploaded.${ext}')`)
    await chooseSheet('January')
    await waitFor(visible(chosenFile))
    await click('.composer .send-btn')
    await waitFor('window.__sheetFixture.requests.length === 1')
    await assertSentWorkbook(0,'January',19)
    await waitFor(visible('.report-md'))
   })
  }
  await check('a workbook with one sheet attaches directly',async()=>{
   await openChat('upload')
   await evaluate(`window.__sheetFixture.attach(${JSON.stringify(composerFile)},'January')`)
   await waitFor(visible(chosenFile))
   assert.equal(await evaluate(visible(picker)),false)
  })
  await check('data models retains the workbook origin across activation changes and a forced retry',async()=>{
   await openModels('active')
   await clickModelSource(/^Use active workbook$/i)
   await chooseSheet('February')
   await startPrediction()
   await waitFor(visible('.dm-failed .btn-outline'))
   await evaluate('window.__sheetFixture.activeWorkbookId="fixture-other"')
   await click('.dm-failed .btn-outline')
   await waitFor(visible('.dm-insert-status .sr-ins-ok'))
   assert.deepEqual(await evaluate('window.__sheetFixture.requests.map(r=>[r.path,r.modelId,r.force])'),
    [['/predict','model-1',null],['/predict','model-1','true']])
   await assertSentWorkbook(0,'February',26)
   await assertSentWorkbook(1,'February',26)
   await assertInsertion('targeted','fixture-book')
   assert(await evaluate(visible('.dm-download')))
  })
  await check('data models uploads the chosen local sheet and hides force when validation is blocking',async()=>{
   predictCanForce=false
   await openModels('upload')
   await evaluate('window.__sheetFixture.attach(".dm-predict input[type=file]")')
   await chooseSheet('January')
   await startPrediction()
   await waitFor(visible('.dm-failed'))
   await assertSentWorkbook(0,'January',19)
   assert.equal(await evaluate(visible('.dm-failed .btn-outline')),false)
  })
  await check('native model upload uses the original file token instead of the active workbook',async()=>{
   predictNeedsForce=false
   await openModels('active')
   await chooseNativeUpload()
   await waitFor('document.querySelector(".dm-destination")?.textContent.includes("original-source.xlsx")')
   await evaluate('window.__sheetFixture.activeWorkbookId="fixture-other"')
   await startPrediction()
   await waitFor(visible('.dm-insert-status .sr-ins-ok'))
   assert.equal(await evaluate('window.__sheetFixture.filePicks'),1)
   await assertSentWorkbook(0,'February',26)
   await assertInsertion('targeted','fixture-upload')
   assert(await evaluate(visible('.dm-download')))
  })
  await check('cancelling a native file picker preserves the previously selected workbook',async()=>{
   await openModels('active')
   await chooseNativeUpload('January')
   await waitFor('document.querySelector(".dm-destination")?.textContent.includes("original-source.xlsx")')
   await evaluate('window.__sheetFixture.cancelFilePick=true')
   await clickModelSource(/^(?:Choose|Change)(?: a| another)? (?:sheet|workbook|file)/i)
   await waitFor('window.__sheetFixture.filePicks===2')
   assert.equal(await evaluate(visible(picker)),false)
   await startPrediction()
   await waitFor(visible('.dm-insert-status .sr-ins-ok'))
   await assertSentWorkbook(0,'January',19)
   await assertInsertion('targeted','fixture-upload')
  })
  await check('an original-workbook insertion failure retains the download and never inserts elsewhere',async()=>{
   await openModels('active')
   await chooseNativeUpload('January')
   await evaluate('window.__sheetFixture.insertFailure=true')
   await startPrediction()
   await waitFor(visible('.dm-insert-status .sr-ins-err'))
   assert.match(await evaluate('document.querySelector(".dm-insert-status").textContent'),/original workbook is read-only/i)
   await assertInsertion('targeted','fixture-upload')
   assert(await evaluate(visible('.dm-download')))
  })
  await check('legacy plugin upload discloses insertion into the active workbook',async()=>{
   await openModels('legacy-host')
   await evaluate('window.__sheetFixture.attach(".dm-predict input[type=file]")')
   await chooseSheet('February')
   await waitFor('document.querySelector(".dm-destination")?.textContent.includes("active in Excel")')
   await evaluate('window.__sheetFixture.activeWorkbookId="fixture-other"')
   await startPrediction()
   await waitFor(visible('.dm-insert-status .sr-ins-ok'))
   await assertInsertion('current','fixture-other')
   assert(await evaluate(visible('.dm-download')))
  })
  await check('the wide data models layout uses three equal columns and contains a wide result preview',async()=>{
   extraModelCount=5
   await resize(1280)
   await openModels('upload',false)
   await waitFor('document.querySelectorAll(".dm-card").length===7')
   const initial=await measureModelLayout()
   assert.equal(initial.columns,3)
   assert(initial.cardWidths.every(width=>Math.abs(width-initial.cardWidths[0])<1))
   assert(initial.workbench.x>=initial.models.right)
   assert(Math.abs(initial.workbench.y-initial.models.y)<2)
   await click('.dm-card-main')
   await waitFor(visible('.dm-workbench .dm-predict'))
   await evaluate('window.__sheetFixture.attach(".dm-predict input[type=file]")')
   await chooseSheet('February')
   await startPrediction()
   await waitFor(visible('.dm-workbench .dm-result .pv-wrap'))
   const completed=await measureModelLayout()
   assert.equal(completed.columns,3)
   assert.deepEqual(completed.cardWidths,initial.cardWidths)
   assert.equal(completed.overflow,0)
   assert(completed.previewOverflow>0)
   assert(await evaluate(visible('.dm-workbench .dm-predict')))
   await shot('en-model-prediction-wide')
  })
  await check('model prediction remains above an adaptive grid on narrower panes',async()=>{
   for(const [width,columns] of [[760,3],[420,2],[340,1]]){
    await resize(width)
    const layout=await measureModelLayout()
    assert.equal(layout.columns,columns,`column count at ${width}px`)
    assert(layout.workbench.y<layout.models.y,`prediction position at ${width}px`)
    assert.equal(layout.overflow,0,`horizontal overflow at ${width}px`)
   }
   await shot('en-model-prediction-narrow')
  })
 } finally {
  predictCanForce=true
  predictNeedsForce=true
  extraModelCount=0
  await resize(420)
  putHistory=savedHistory
  await evaluate(savedProbe===null
   ? 'localStorage.removeItem("analysis-agent.probe-pass.v1")'
   : `localStorage.setItem("analysis-agent.probe-pass.v1",${JSON.stringify(savedProbe)})`)
  await send('Page.removeScriptToEvaluateOnNewDocument',{identifier:script.identifier})
 }
}
function disclosure(label){
 return `[...document.querySelectorAll('button[aria-expanded]')].find(button=>button.textContent.includes(${JSON.stringify(label)}))`
}
function visible(selector){
 return `!!document.querySelector(${JSON.stringify(selector)})?.getClientRects().length`
}
function preciseSliderInput(field){
 return `document.getElementById(${JSON.stringify('st-'+field)})?.closest('.st-slider')?.querySelector('input[type="number"]')`
}
async function moveSliderByKey(field,key,windowsVirtualKeyCode,value,precise=false){
 const editor=precise?preciseSliderInput(field):`document.getElementById(${JSON.stringify('st-'+field)})`
 await evaluate(`${editor}.focus()`)
 await send('Input.dispatchKeyEvent',{type:'keyDown',key,code:key,windowsVirtualKeyCode})
 await send('Input.dispatchKeyEvent',{type:'keyUp',key,code:key,windowsVirtualKeyCode})
 await waitFor(`${preciseSliderInput(field)}?.value === ${JSON.stringify(value)}`)
}
async function changeSettingsFields(values){
 await evaluate(`(() => {
  const setValue=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set
  for(const [key,value] of Object.entries(${JSON.stringify(values)})){
   const field=document.querySelector('#st-'+key)
   setValue.call(field,value)
   field.dispatchEvent(new Event('input',{bubbles:true}))
  }
 })()`)
}
async function checkSettings(language){
 const english=language==='en'
 const reasoning=disclosure(english?'Reasoning model':'推理模型')
 const vision=disclosure(english?'Vision model':'视觉模型')
 const sandbox=disclosure(english?'Cloud sandbox':'云沙箱')
 const advanced=disclosure(english?'Advanced settings':'高级选项')
 const mining=disclosure(english?'Model training':'模型训练')
 await evaluate('window.__triggerView("settings")')
 await waitFor(`!!(${advanced}) && ${visible('#st-BASE_URL')}`)
 await check(language+' settings prioritize essentials and hide advanced groups',async()=>{
  assert.deepEqual(await evaluate(`[${reasoning},${vision},${sandbox},${advanced}].map(button=>button.getAttribute('aria-expanded'))`),
   ['true','false','false','false'])
  for(const selector of ['#st-TAVILY_API_KEY','#st-MAX_REVIEW_RETRY','#st-MINING_PASS_METRIC']){
   assert.equal(await evaluate(visible(selector)),false,selector)
  }
  assert.equal(await evaluate(`!!(${mining})?.getClientRects().length`),false)
 })
 await check(language+' language controls are visible in basic settings and local copy is translated',async()=>{
  assert(await evaluate(visible('.st-basic .st-language-options')))
  assert.deepEqual(await evaluate('[...document.querySelectorAll(".st-language-options button")].map(button=>[button.textContent,button.getAttribute("aria-pressed")])'),
   [['中文',english?'false':'true'],['English',english?'true':'false']])
  const hint=english?'Save and refresh to apply the new interface language.':'保存后刷新，应用新的界面语言。'
  assert((await evaluate('document.querySelector(".st-language .st-desc").textContent')).includes(hint))
  assert.equal(await evaluate('document.getElementById("st-BASE_URL-desc").textContent'),
   english?'Fixture instructions for the API endpoint.':'示例接口地址说明')
 })
 await check(language+' connection test displays the localized backend response',async()=>{
  await evaluate('document.querySelector("#st-panel-model .st-probe button").click()')
  await waitFor(visible('#st-panel-model .st-probe-r'))
  assert.equal(await evaluate('document.querySelector("#st-panel-model .st-probe-sum").textContent'),
   english?'Fixture connection result.':'示例连接结果。')
 })
 await check(language+' delivery controls use half-point steps and explain model metrics',async()=>{
  const sliders=await evaluate(`['REVIEW_PASS_SCORE','MINING_PASS_THRESHOLD'].map(key=>{
   const input=document.querySelector('#st-'+key)
   return {type:input.type,min:input.min,max:input.max,step:input.step,value:input.value}
  })`)
  assert.deepEqual(sliders,[
   {type:'range',min:'1',max:'10',step:'0.5',value:'9'},
   {type:'range',min:'0',max:'10',step:'0.5',value:'8'},
  ])
  assert.deepEqual(await evaluate(`['REVIEW_PASS_SCORE','MINING_PASS_THRESHOLD'].map(key=>{
   const editor=document.getElementById('st-'+key).closest('.st-slider').querySelector('input[type="number"]')
   return [editor.value,editor.step]
  })`),[['9','0.5'],['8','0.5']])
  const text=await evaluate('document.querySelector(".st-scroll").innerText')
  for(const label of english?['Delivery review','Data analysis delivery','Model delivery']:['交付评审','数据分析交付','模型交付']){
   assert(text.includes(label),label)
  }
  assert.match(text,english?/macro F1/i:/宏平均\s*F1/)
  assert.match(text,/R²/)
  assert.match(text,/8\.5[^0-9]*0\.85/)
  assert(await evaluate(`(() => {
   const analysisSlider=document.querySelector('#st-REVIEW_PASS_SCORE')
   return Boolean(((${vision}).compareDocumentPosition(analysisSlider) & Node.DOCUMENT_POSITION_FOLLOWING) &&
    (analysisSlider.compareDocumentPosition(${sandbox}) & Node.DOCUMENT_POSITION_FOLLOWING))
  })()`))
 })
 await shot(language+'-settings')
 await check(language+' model API reuse hint and sandbox are available from basic settings',async()=>{
  await evaluate(`(${vision}).click()`)
  await waitFor(visible('#st-VISION_API_KEY'))
  const hint=english?'If the same model supports reasoning and image input':'如果同一个模型支持推理和图像输入'
  assert((await evaluate('document.querySelector(".st-scroll").innerText')).includes(hint),hint)
  await evaluate(`(${sandbox}).click()`)
  await waitFor(visible('#st-DAYTONA_API_KEY'))
  assert.equal(await evaluate(visible('#st-TAVILY_API_KEY')),false)
  assert(await evaluate('document.querySelector(".st-scroll").scrollWidth === document.querySelector(".st-scroll").clientWidth'))
 })
 await check(language+' advanced settings reveal agent controls',async()=>{
  await evaluate(`(${advanced}).click()`)
  await waitFor(`!!(${mining})`)
  assert.equal(await evaluate(`(${mining}).getAttribute('aria-expanded')`),'false')
  await evaluate(`(${mining}).click()`)
  await waitFor(visible('#st-MINING_PASS_METRIC'))
  assert.equal(await evaluate('document.querySelector("#st-panel-advanced-mining .st-group-desc").textContent'),
   english?'Fixture training options.':'示例训练选项。')
  assert.equal(await evaluate('document.querySelector("#st-MINING_PASS_METRIC").value'),'f1_macro')
  assert.deepEqual(await evaluate('[...document.querySelector("#st-MINING_PASS_METRIC").options].map(option=>option.textContent)'),
   english?['Macro F1','Macro recall','Accuracy']:['宏平均 F1','宏平均召回率','准确率'])
 })
}
async function checkLessonGraph(language) {
 const english=language==='en'
 await send('Emulation.setDeviceMetricsOverride',{width:900,height:800,deviceScaleFactor:1,mobile:false})
 try {
  await evaluate(`(() => {
   const layers={labels:[],hovers:[],painted:false}
   const proto=CanvasRenderingContext2D.prototype
   const fillText=proto.fillText
   const clearRect=proto.clearRect
   function layer(ctx) {
    if(ctx.canvas.classList.contains('sigma-labels'))return 'labels'
    if(ctx.canvas.classList.contains('sigma-hovers'))return 'hovers'
   }
   proto.fillText=function(text,x,y,...rest) {
    const key=layer(this)
    if(key)layers[key].push({text,x,y})
    return fillText.call(this,text,x,y,...rest)
   }
   proto.clearRect=function(...args) {
    const key=layer(this)
    if(key) {layers[key]=[];layers.painted=true}
    return clearRect.apply(this,args)
   }
   window.__lessonCanvasLayers=layers
  })()`)
  await evaluate('window.__triggerView("lessons")')
  await waitFor('!!document.querySelector(".lg-canvas canvas.sigma-labels") && window.__lessonCanvasLayers.painted')
  const labelToggle='.lg-tool[title='+JSON.stringify(english?'Show node labels':'显示节点名称')+']'
  const toggle=`document.querySelector(${JSON.stringify(labelToggle)})`
  const labels='window.__lessonCanvasLayers.labels'
  const renderedLabels=`[...new Set([...window.__lessonCanvasLayers.labels,...window.__lessonCanvasLayers.hovers].map(({text})=>text))]`
  const move=({x,y},buttons=0)=>send('Input.dispatchMouseEvent',{type:'mouseMoved',x,y,buttons})
  const mouseButton=(type,{x,y})=>send('Input.dispatchMouseEvent',{type,x,y,button:'left',clickCount:1})
  const locateLabel=async (label)=>{
   const entry=await evaluate(`${labels}.find(({text})=>text===${JSON.stringify(label)})`)
   assert(entry, label)
   return entry
  }
  await check(language+' knowledge graph localizes controls with node labels off by default',async()=>{
   assert.equal(await evaluate('document.querySelector(".view-title").textContent'),english?'Knowledge graph':'知识关系图')
   assert.equal(await evaluate('document.querySelector(".lg-select option").textContent'),english?'Active only':'只看使用中')
   assert((await evaluate('document.querySelector(".lg-legend").textContent')).includes(english?'Effective practice':'有效做法'))
   assert.equal(await evaluate(`${toggle}.getAttribute("aria-pressed")`),'false')
   assert.deepEqual(await evaluate(renderedLabels),[])
  })
  await evaluate(`${toggle}.click()`)
  await waitFor(`${labels}.length===2`)
  const initialPattern=await locateLabel(lessonTitle)
  const initialDecision=await locateLabel(decisionNode.label)
  const {left,top}=await evaluate('document.querySelector(".lg-canvas").getBoundingClientRect().toJSON()')
  // Sigma draws text 3 px past the node radius and one third of the 12 px label size below center.
  const nodePoint=({x,y},radius)=>({x:Math.round(left+x-radius-3),y:Math.round(top+y-4)})
  const start=nodePoint(initialPattern,17)
  await check(language+' node label toggle and pointer hover preserve the source title',async()=>{
   assert.equal(await evaluate(`${toggle}.getAttribute("aria-pressed")`),'true')
   await evaluate(`${toggle}.click()`)
   await waitFor(`${renderedLabels}.length===0`)
   await move(start)
   await waitFor(`${renderedLabels}.includes(${JSON.stringify(lessonTitle)})`)
   assert.deepEqual(await evaluate(renderedLabels),[lessonTitle])
   await move({x:12,y:12})
   await waitFor(`${renderedLabels}.length===0`)
  })
  await check(language+' drags a node without panning the graph or opening its details',async()=>{
   const offset={x:start.x>450?-45:45,y:start.y>400?-50:50}
   const end={x:start.x+offset.x,y:start.y+offset.y}
   await move(start)
   await mouseButton('mousePressed',start)
   await move(end,1)
   await mouseButton('mouseReleased',end)
   await move({x:12,y:12})
   await waitFor(`${renderedLabels}.includes(${JSON.stringify(lessonTitle)})`)
   assert.equal(await evaluate('!!document.querySelector(".lg-detail")'),false)
   await evaluate(`${toggle}.click()`)
   await waitFor(`${labels}.length===2`)
   const movedPattern=await locateLabel(lessonTitle)
   const stationaryDecision=await locateLabel(decisionNode.label)
   assert(Math.abs(movedPattern.x-initialPattern.x-offset.x)<2)
   assert(Math.abs(movedPattern.y-initialPattern.y-offset.y)<2)
   assert.deepEqual(stationaryDecision, initialDecision)
   await evaluate(`${toggle}.click()`)
   const point=nodePoint(movedPattern,17)
   await move(point)
   await mouseButton('mousePressed',point)
   await mouseButton('mouseReleased',point)
  })
  await waitFor('document.querySelector(".lg-detail-title")?.textContent===' + JSON.stringify(lessonTitle))
  await check(language+' lesson detail localizes headings while retaining backend labels, rules and source text',async()=>{
   const text=await evaluate('document.querySelector(".lg-detail").innerText')
   for(const content of [lessonTitle,'分析工作流原文','复核汇总数据','按地区汇总销售额。','保留原始记录。','请核对本月销售额。','销售额']){
    assert(text.includes(content),content)
   }
   for(const label of english?['Rule','Sources (1)','Mark as absorbed']:['规则','来源记录 1','标为已吸收']){
    assert(text.includes(label),label)
   }
  })
 } finally {
  await send('Emulation.setDeviceMetricsOverride',{width:420,height:1300,deviceScaleFactor:1,mobile:false})
 }
}
async function checkManagementViews(language) {
 const english=language==='en'
 await evaluate('window.__triggerView("models")')
 await waitFor('document.querySelectorAll(".dm-card").length === 2')
 await check(language+' data models localize labels and keep column names and unknown codes',async()=>{
  assert.deepEqual(await evaluate('[...document.querySelectorAll(".dm-card .dm-tag")].slice(0,3).map(el=>el.textContent.trim())'),
   english?['Random forest','Binary classification','Below target']:['随机森林','二分类','未达标'])
  assert.equal(await evaluate('document.querySelector(".dm-target").textContent'),english?'Predict “是否退货”':'预测「是否退货」')
  assert.equal(await evaluate('document.querySelector(".dm-cols-list").textContent'),english?'销售额, 地区':'销售额、地区')
  assert.equal(await evaluate('document.querySelectorAll(".dm-card")[1].querySelector(".dm-tag").textContent'),'可用')
 })
 await shot(language+'-data-models')
 await evaluate('window.__triggerView("vizStudio")')
 await waitFor('document.querySelectorAll(".vz-caption").length === 14')
 await evaluate('document.querySelector(".vz-gen-open").click()')
 await check(language+' chart studio localizes groups and controls and keeps server titles',async()=>{
  assert.equal(await evaluate('document.querySelector(".view-title").textContent'),english?'Chart studio':'图基工坊')
  assert.deepEqual(await evaluate('[...document.querySelectorAll(".vz-grid")].map(grid=>grid.querySelector(".vz-caption").textContent)'),['Sales by region','目标达成情况'])
  assert((await evaluate('document.querySelector(".vz-group-h").textContent')).includes(english?'Single charts':'单一图'))
  assert((await evaluate('document.querySelector(".vz-gen-input").placeholder')).startsWith(english?'Describe a chart':'说一句'))
 })
 await shot(language+'-chart-studio')
 if(!english) await checkChartStudioLayout()
 await evaluate('window.__triggerView("mcpStudio")')
 await waitFor('!!document.querySelector(".mcp-row-h") && !!document.querySelector(".gm-content")')
 await evaluate('document.querySelector(".mcp-row-h").click()')
 await waitFor('!!document.querySelector(".mcp-tool-desc")')
 await check(language+' MCP localizes status, risk, and memory metadata while preserving content',async()=>{
  assert.equal(await evaluate('document.querySelector(".st-degraded").textContent'),english?'Partially available':'部分可用')
  assert.equal(await evaluate('document.querySelector(".mcp-risk.r-read").textContent'),english?'Read-only':'只读')
  assert.equal(await evaluate('document.querySelector(".mcp-tool-desc").textContent'),'Lists files in 华东')
  assert.equal(await evaluate('document.querySelector(".gm-content").textContent'),'分析文件保存在华东目录')
  assert.equal(await evaluate('document.querySelector(".gm-kind").textContent'),english?'Experience':'经验')
 })
 await shot(language+'-mcp-studio')
 await evaluate(`(() => {
  document.querySelector('.mcp-add-btn').click()
 })()`)
 await waitFor('!!document.querySelector(".mcp-paste")')
 await evaluate(`(() => {
  const field=document.querySelector('.mcp-paste')
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(field,'{"mcpServers":{}}')
  field.dispatchEvent(new Event('input',{bubbles:true}))
 })()`)
 await waitFor('!!document.querySelector(".mcp-modal-actions .is-rec:not(:disabled)")')
 await evaluate('document.querySelector(".mcp-modal-actions .is-rec").click()')
 await waitFor('!!document.querySelector(".mcp-step-name") && !!document.querySelector(".mcp-verdict-reason")')
 await check(language+' MCP verification localizes steps and keeps credential action and server details',async()=>{
  assert.equal(await evaluate('document.querySelector(".mcp-step-name").textContent'),english?'List tools':'列出工具')
  assert.equal(await evaluate('document.querySelector(".mcp-modal .mcp-inline-link").textContent.trim()'),english?'Open settings':'去设置')
  assert.equal(await evaluate('document.querySelector(".mcp-verdict-reason").textContent'),serverFixture.reason)
 })
}
async function checkChartStudioLayout() {
 const resize=width=>send('Emulation.setDeviceMetricsOverride',{width,height:1300,deviceScaleFactor:1,mobile:false})
 const measure=()=>evaluate(`Array.from(document.querySelectorAll('.vz-grid'), grid =>
  Array.from(grid.querySelectorAll('.vz-poster'), poster => {
   const {x,y,width,height}=poster.getBoundingClientRect()
   return {x,y,width,height}
  }))`)
 try {
  await resize(1280)
  await evaluate('document.querySelector(".vz-gen-open").click()')
  const layout=await measure()
  await check('Chart studio opens with 4 single and 3 composite columns of equal-size 4:3 posters',async()=>{
   assert.deepEqual(layout.map(cards=>new Set(cards.map(card=>card.x)).size),[4,3])
   for(const cards of layout){
    for(const {width,height} of cards){
     assert(Math.abs(width-cards[0].width)<1)
     assert(Math.abs(height-width*0.75)<1)
    }
   }
   await evaluate('document.querySelector(".vz-toolbar .link-btn").click()')
   await waitFor('!document.querySelector(".vz-scroll")')
   await evaluate('window.__triggerView("vizStudio")')
   await waitFor('document.querySelectorAll(".vz-caption").length === 14')
   assert.deepEqual(await measure(),layout)
  })
  await check('Chart studio reflows without horizontal overflow in narrow panes',async()=>{
   for(const [width,columns] of [[760,2],[420,1]]){
    await resize(width)
    assert.deepEqual((await measure()).map(cards=>new Set(cards.map(card=>card.x)).size),[columns,columns])
    assert(await evaluate('[...document.querySelectorAll(".vz-scroll,.vz-toolbar")].every(el=>el.scrollWidth===el.clientWidth)'))
   }
  })
 } finally {
  await resize(420)
 }
}
try {
 let pages
 for(let i=0;i<100;i++){try{pages=await(await fetch('http://127.0.0.1:9391/json')).json();break}catch{await sleep(100)}}
 assert(pages?.length,'Headless browser failed to start')
 socket=new WebSocket(pages.find(p=>p.type==='page').webSocketDebuggerUrl)
 await new Promise(r=>socket.addEventListener('open',r,{once:true}))
 socket.addEventListener('message',async event=>{const msg=JSON.parse(event.data);if(msg.id){const p=pending.get(msg.id);pending.delete(msg.id);if(msg.error)p?.reject(Error(JSON.stringify(msg.error)));else p?.resolve(msg.result)}else if(msg.method==='Fetch.requestPaused'&&!shuttingDown){try{await mock(msg.params)}catch(e){if(!shuttingDown)console.error(e)}}})
 await send('Page.enable');await send('Runtime.enable');await send('Fetch.enable',{patterns:[{urlPattern:'http://127.0.0.1:38471/*'}]})
 await send('Emulation.setDeviceMetricsOverride',{width:420,height:1300,deviceScaleFactor:1,mobile:false})
 await checkSettingsHeartbeat()
 await checkBackendRestart()
 await checkWorkbookSources()
 for(const language of ['zh','en']){
  lang=language
  await navigate('http://127.0.0.1:3191');await waitFor('typeof window.__triggerView === "function" && document.querySelector(".welcome") !== null')
  await checkSettings(language)
  const targetLanguage=language==='zh'?'en':'zh-CN'
  await evaluate(`document.querySelectorAll('.st-language-options button')[${language==='zh'?1:0}].click()`)
  await waitFor('!document.querySelector(".st-foot .btn-primary").disabled')
  await evaluate('document.querySelector(".st-foot .btn-primary").click()')
  await waitFor('!!document.querySelector(".st-apply-language")')
  await check(language+' language save shows Refresh without restart copy',async()=>{
   assert.notEqual(await evaluate('document.documentElement.lang'),targetLanguage)
   assert(!(await evaluate('document.querySelector(".st-language").innerText.match(/重启|restart/i) !== null')))
   assert.equal(await evaluate('document.querySelector(".st-apply-language").innerText'),language==='zh'?'刷新并返回工作区':'Refresh and return to workspace')
   assert.equal(await evaluate('document.getElementById("st-BASE_URL-desc").textContent'),
    language==='en'?'Fixture instructions for the API endpoint.':'示例接口地址说明')
   assert.equal(await evaluate('document.querySelector(".st-language-options button[aria-pressed=true]").textContent'),
    language==='en'?'中文':'English')
  })
  if(language==='zh'){
   backendAvailable=false
   await evaluate('window.dispatchEvent(new Event("focus"))')
   await waitFor('!!document.querySelector(".language-connection")')
   await check('offline keeps last language with connection notice',async()=>assert.equal(await evaluate('document.documentElement.lang'),'zh-CN'))
   await evaluate('document.querySelector(".st-apply-language").click()')
   await waitFor('!!document.querySelector(".st-notice.err")')
   await check('failed language refresh keeps the settings page and allows a retry',async()=>{
    assert(await evaluate('!!document.querySelector(".st-apply-language:not(:disabled)")'))
    assert.equal(await evaluate('document.documentElement.lang'),'zh-CN')
   })
   backendAvailable=true
  }
  await evaluate('document.querySelector(".st-apply-language").click()')
  await waitFor(`document.documentElement.lang === ${JSON.stringify(targetLanguage)} && !!document.querySelector('.composer-input')`)
  await check(language+' language refresh applies the saved language and returns to chat',async()=>{
   assert.equal(await evaluate('!!document.querySelector(".st-language-options")'),false)
  })
  await check(targetLanguage+' assistant switch localizes both choices',async()=>{
   assert.deepEqual(
    await evaluate('[...document.querySelectorAll(".mode-switch .ms-title, .mode-switch .ms-desc")].map(el=>el.textContent)'),
    targetLanguage==='en'
     ? ['Tabula','Analysis · Models · Scripts','General AI','Folders · Git · Open tasks']
     : ['Tabula','分析 · 建模 · 脚本','通用 AI','目录 · git · 开放任务'],
   )
  })
  await checkManagementViews(targetLanguage==='en'?'en':'zh')
  await checkLessonGraph(targetLanguage==='en'?'en':'zh')
  await navigate('http://127.0.0.1:3191/scripts/i18n-fixture.html?lang='+language);await waitFor('!!window.__session')
  await evaluate('document.querySelector(".think-header").click()');await sleep(100)
  const text=await evaluate('document.body.innerText')
  await check(language+' review states and real data',async()=>{
   assert(text.includes('销售额'));assert(text.includes('华东'))
   if(language==='en'){for(const expected of ['Data loading','Chart 01','1 line','36 lines','Review unavailable; workflow continued','Review status unknown','Score 9/10','Score 3/10'])assert(text.includes(expected),expected)}
   else for(const expected of ['数据加载','图表 01','未完成评审，流程继续','评审状态未知'])assert(text.includes(expected),expected)
   assert.equal(await evaluate('document.querySelectorAll(".review.pass").length'),1)
   assert(!(await evaluate('Array.from(document.querySelectorAll(".review.neutral")).some(e=>e.innerText.includes("0/10"))')))
  })
  await shot(language+'-analysis')
  await evaluate('document.querySelectorAll(".rc-card .it-actions button")[1].click()')
  await check(language+' review selection preserves resume contract',async()=>assert.equal(await evaluate('window.__lastResume.value.target'),'ui_design'))
 }
 lang='en'
 await navigate('http://127.0.0.1:3191')
 await waitFor('!!document.querySelector(".welcome")')
 await evaluate('window.__triggerView("settings")')
 await waitFor('!!document.querySelector("#st-BASE_URL")')
 await check('data analysis increments match across the slider and the numeric editor',async()=>{
  await moveSliderByKey('REVIEW_PASS_SCORE','ArrowLeft',37,'8.5')
  await moveSliderByKey('REVIEW_PASS_SCORE','ArrowUp',38,'9',true)
  await moveSliderByKey('REVIEW_PASS_SCORE','ArrowDown',40,'8.5',true)
  assert.equal(await evaluate('document.querySelector("#st-REVIEW_PASS_SCORE").value'),'8.5')
 })
 await moveSliderByKey('MINING_PASS_THRESHOLD','ArrowRight',39,'8.5')
 const advancedSettings='document.querySelector(\'button[aria-controls="st-advanced-content"]\')'
 const analysisSettings='document.querySelector(\'button[aria-controls="st-panel-advanced-analysis"]\')'
 await evaluate(`${advancedSettings}.click()`)
 await waitFor(`!!${analysisSettings}`)
 await evaluate(`${analysisSettings}.click()`)
 await waitFor(visible('#st-MAX_REVIEW_RETRY'))
 await changeSettingsFields({
  BASE_URL:'https://updated.example.test',
  MAX_REVIEW_RETRY:'-1',
 })
 await evaluate(`${analysisSettings}.click()`)
 await waitFor(`!${visible('#st-MAX_REVIEW_RETRY')}`)
 await evaluate(`${advancedSettings}.click()`)
 await waitFor(`${advancedSettings}.getAttribute('aria-expanded') === 'false'`)
 await waitFor('!!document.querySelector(".st-foot .btn-primary:not(:disabled)")')
 rejectSettingsSave=true
 await evaluate('document.querySelector(".st-foot .btn-primary").click()')
 await waitFor('document.querySelector(".st-notice.err")?.innerText === "Invalid settings"')
 await check('failed non-language save reveals the invalid advanced field and keeps the drafts',async()=>{
  assert.equal(lastSettingsWrite.MAX_REVIEW_RETRY,-1)
  assert.deepEqual(await evaluate(`[${advancedSettings},${analysisSettings}].map(button=>button.getAttribute('aria-expanded'))`),
   ['true','true'])
  assert.equal(await evaluate('document.querySelector("#st-BASE_URL").value'),'https://updated.example.test')
  assert.equal(await evaluate('document.querySelector("#st-MAX_REVIEW_RETRY").value'),'-1')
  assert(await evaluate(visible('#st-MAX_REVIEW_RETRY-error')))
  assert.equal(await evaluate('document.querySelector("#st-MAX_REVIEW_RETRY-error").textContent'),'Review retries must be at least 0')
 })
 await changeSettingsFields({MAX_REVIEW_RETRY:'2'})
 await waitFor(`!${visible('#st-MAX_REVIEW_RETRY-error')}`)
 rejectSettingsSave=false
 await evaluate('document.querySelector(".st-foot .btn-primary").click()')
 await waitFor('!!document.querySelector(".composer-input")')
 await check('successful non-language save returns to chat',async()=>{
  assert.equal(await evaluate('!!document.querySelector(".st-language-options")'),false)
  assert.deepEqual(lastSettingsWrite,{
   BASE_URL:'https://updated.example.test',
   REVIEW_PASS_SCORE:8.5,
   MINING_PASS_THRESHOLD:0.85,
   MAX_REVIEW_RETRY:2,
  })
 })
 await check('legacy integer scores and precise model thresholds retain their backend values',async()=>{
  analysisScoreType='int'
  modelThreshold=0.805
  try {
   await evaluate('window.__triggerView("settings")')
   await waitFor(visible('#st-REVIEW_PASS_SCORE'))
   assert.equal(await evaluate('document.querySelector("#st-REVIEW_PASS_SCORE").step'),'1')
   assert.match(await evaluate('document.querySelector("#st-REVIEW_PASS_SCORE-desc").textContent'),/only accepts whole-number scores/)
   assert.equal(await evaluate(`${preciseSliderInput('MINING_PASS_THRESHOLD')}?.value`),'8.05')
   assert(await evaluate('document.querySelector(".st-foot .btn-primary").disabled'))
  } finally {
   analysisScoreType='float'
   modelThreshold=0.8
  }
 })
 await check('snapshot app_lang takes precedence and legacy invalid or missing language defaults to zh',async()=>{
  assert.deepEqual(await evaluate(`(async()=>{
   const {readLanguage}=await import('/src/services/i18n.ts')
   const groups=value=>[{items:[{key:'APP_LANG',value}]}]
   return [
    readLanguage({app_lang:'en',groups:groups('zh')}),
    readLanguage({app_lang:'zh',groups:groups('en')}),
    readLanguage({app_lang:'unknown',groups:groups('en')}),
    readLanguage({groups:groups('en')}),
    readLanguage({groups:groups('unknown')}),
    readLanguage({groups:[]}),
   ]
  })()`),['en','zh','en','en','zh','zh'])
 })
 for(const test of ['ok','cut','report-fail','report-empty','future','route-error']){
  scenario=test;putHistory=[]
  await navigate('http://127.0.0.1:3191/scripts/i18n-fixture.html?lang=en');await waitFor('!!window.__session')
  const intent=await evaluate('window.__session.send("分析销售额")');await waitFor('window.__session.busy === false');await sleep(200)
  await check('SSE '+test+' completion/history',async()=>{
   const completed=test==='ok'||test==='future'
   assert.equal(intent,completed?'analysis':null)
   assert.equal(putHistory.at(-1)?.status,completed?'done':'failed')
   const review=putHistory.at(-1)?.messages.find(m=>m.kind==='review');assert(review)
   assert.equal(review.reviewStatus,test==='future'?'unknown':'unavailable')
   if(test==='cut')assert(putHistory.at(-1).messages.some(m=>m.detail?.includes('thread_id=test-analysis')))
  })
  if(test==='ok'){
   await evaluate('window.__session.reset()')
   const replay=await evaluate('(async()=>{const {getHistory}=await import("/src/services/analysisApi.ts");return await getHistory("test-analysis")})()')
   await check('history reread retains unavailable status',async()=>assert.equal(replay.messages.find(m=>m.kind==='review').reviewStatus,'unavailable'))
  }
 }
 scenario='expired'
 await evaluate('window.__session.resume("missing-card", "test-analysis", {action:"confirm"})')
 await check('expired resume has localized error',async()=>assert((await evaluate('document.body.innerText')).includes('This pending task has expired')))
 scenario='recovered'
 putHistory=[]
 await evaluate(`localStorage.setItem('analysis-agent.probe-pass.v1', ${JSON.stringify(JSON.stringify({llm:probe,vision:probe}))})`)
 await navigate('http://127.0.0.1:3191')
 await waitFor('!!document.querySelector(".welcome")')
 await evaluate('window.__triggerView("chat")')
 await waitFor('!!document.querySelector(".composer-input")')
 await evaluate(`(() => {
   const input = document.querySelector('.composer-input');
   Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, 'pls do sales analysis');
   input.dispatchEvent(new Event('input', { bubbles: true }));
 })()`)
 await waitFor('!!document.querySelector("button.send-btn:not(:disabled)")')
 await evaluate('document.querySelector("button.send-btn").click()')
 await waitFor('document.querySelector(".report-toolbar + .report-scroll")?.innerText.includes("销售额")')
 await sleep(200)
 await check('recovered step error opens report and saves completed history',async()=>{
  assert.equal(putHistory.at(-1)?.status,'done')
  assert(putHistory.at(-1).messages.some(m=>m.error && m.text.includes('statistical_analysis')))
 })
 putHistory.at(-1).status='failed'
 await evaluate('window.__triggerView("history")')
 await waitFor('!!document.querySelector(".hs-open")')
 await evaluate('document.querySelector(".hs-open").click()')
 await waitFor('document.querySelector(".hs-result")?.innerText.includes("销售额")')
 await check('old failed history exposes the saved report',async()=>{
  assert.equal(await evaluate('document.querySelector(".hs-status").innerText'),'Report available')
  assert(!(await evaluate('document.body.innerText.includes("No result")')))
 })
  const miningHistory={}
  for(const [test,status] of Object.entries({
   'mining-recovered':'done','mining-missing':'failed','mining-no-metrics':'failed',
   'mining-route-error':'failed','mining-interrupted':'interrupted',
  })){
   scenario=test;putHistory=[]
   await navigate('http://127.0.0.1:3191/scripts/i18n-fixture.html?lang=en');await waitFor('!!window.__session')
   const intent=await evaluate(`window.__session.send(${JSON.stringify(test)})`)
   await waitFor('window.__session.busy === false');await sleep(200)
   await check('training history '+test,async()=>{
    const record=putHistory.at(-1)
    assert.equal(record?.status,status)
    assert.equal(intent,status==='done'?'mining':null)
    assert.equal(record.messages.some(m=>m.kind==='mining_result'),status==='done')
    if(status==='done')assert(record.messages.some(m=>m.error && m.text==='Training code review failed'))
    miningHistory[test]=record
   })
  }
  legacyMiningHistory=[
   {...miningHistory['mining-recovered'],threadId:'old-trained',status:'failed'},
   {...miningHistory['mining-missing'],threadId:'old-failed'},
  ]
  const writeCount=putHistory.length
  await navigate('http://127.0.0.1:3191');await waitFor('!!document.querySelector(".welcome")')
  await evaluate('window.__triggerView("history")')
  await waitFor('document.querySelectorAll(".history-item").length === 2')
  await check('legacy training history fixes drawer, list and detail without writing',async()=>{
   assert.deepEqual((await evaluate('[...document.querySelectorAll(".history-item .status")].map(x=>x.textContent)')).sort(),['Completed','Failed'])
   await evaluate('document.querySelector("button.size-btn").click(); document.querySelector(".dh-toggle").click()')
   await waitFor('!!document.querySelector(".dh-group-h")')
   await evaluate('[...document.querySelectorAll(".dh-group-h[aria-expanded=false]")].forEach(b=>b.click())')
   await waitFor('document.querySelectorAll(".dh-dot").length === 2')
   assert.deepEqual((await evaluate('[...document.querySelectorAll(".dh-dot")].map(x=>x.title)')).sort(),['Completed','Failed'])
   await evaluate('document.querySelector(".dh-item:has(.dh-dot.done)").click()')
   await waitFor('!!document.querySelector(".mining-result")')
   assert.equal(await evaluate('document.querySelector(".hs-status").textContent'),'Completed')
   assert.equal(putHistory.length,writeCount)
   assert.equal(legacyMiningHistory[0].status,'failed')
  })
 console.log(`${checks} checks passed. Screenshots: ${out}`)
 fs.writeFileSync(path.join(out,'results.json'),JSON.stringify({checks,passed:true,scope:'Browser fixtures with intercepted settings and SSE; no live backend calls'},null,2))
} catch(error) {console.error(await evaluate('document.body.innerText').catch(()=>''));await shot('failure').catch(()=>{});throw error}
finally {
 shuttingDown=true
 for(const p of pending.values())p.resolve({})
 pending.clear()
 if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify({id:++id,method:'Browser.close'}))
 await sleep(250)
 socket?.close();browser.kill();await server.close()
}
