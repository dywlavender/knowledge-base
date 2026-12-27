import test from 'node:test'
import assert from 'node:assert/strict'
import {score,summarize,stability,report} from '../run-eval.mjs'
import {aggregateReviews,renderConsensusReport} from '../consensus-review.mjs'

const q={id:'loan',question:'排查 LegacyLimit.java 是否仍在生效',expected_files:['loan/Test.java'],expected_skills:['loan-knowledge'],required_points:['x','y'],forbidden_errors:['bad']}
const trace={answer:'loan/Test.java',input:20,output:8,ms:130,calls:[{tool:'read',ok:true,path:'loan/Test.java'},{tool:'skill',ok:true,skill:'loan-knowledge'}]}
const verdict={points:[1,1],violations:[false],reason:'ok'}
test('hard gates override semantic score',()=>{
 const r=score(q,trace,verdict)
 assert.equal(r.pass,1)
 assert.equal(r.recall,1)
 assert.equal(r.skills,1)
 assert.equal(score(q,{...trace,answer:'LegacyLimit.java 已下线，当前走 loan/Test.java'},verdict).pass,1)
 assert.equal(score(q,{...trace,answer:'Fake.java'},verdict).pass,0)
 assert.equal(score(q,trace,{...verdict,violations:[true]}).pass,0)
 assert.equal(score(q,trace,{...verdict,points:[1,.5]}).coverage,.75)
 assert.throws(()=>score(q,trace,{...verdict,points:[]}))
})
test('regression is first, improvements and deltas visible',()=>{
 const good=score(q,trace,verdict),bad=score(q,{...trace,calls:[]},verdict)
 const rows=[{...good,side:'A',run:1},{...bad,side:'B',run:1},{...bad,id:'win',side:'A',run:1},{...good,id:'win',side:'B',run:1}]
 assert.equal(summarize(rows).pass,.5)
 assert.equal(summarize(rows).passAll,null)
 const md=report(rows)
 assert.match(md,/退化预警[^]*### loan[^]*提升案例[^]*### win/)
 assert.match(md,/百分点/)
 assert.match(md,/本次为单轮评测/)
})
test('multi-run stability computes Pass^N, agreement, point stability, and flaky cases',()=>{
 const passRow=score(q,trace,verdict)
 const flakyFail=score(q,trace,{points:[1,0],violations:[false],reason:'missed y'})
 const rows=[
   // Candidate (B): loan is stable PASS across 3 runs; drift is flaky (2/3 PASS)
   {...passRow,id:'loan',side:'B',run:1},{...passRow,id:'loan',side:'B',run:2},{...passRow,id:'loan',side:'B',run:3},
   {...passRow,id:'drift',side:'B',run:1},{...flakyFail,id:'drift',side:'B',run:2},{...passRow,id:'drift',side:'B',run:3},
   // Baseline (A): both fail consistently across 3 runs
   {...flakyFail,id:'loan',side:'A',run:1},{...flakyFail,id:'loan',side:'A',run:2},{...flakyFail,id:'loan',side:'A',run:3},
   {...flakyFail,id:'drift',side:'A',run:1},{...flakyFail,id:'drift',side:'A',run:2},{...flakyFail,id:'drift',side:'A',run:3},
 ]
 const stB=stability(rows.filter(r=>r.side==='B'))
 assert.equal(stB.runs,3)
 assert.equal(stB.passAll,.5)
 assert.equal(stB.agreement,.5)
 assert.equal(stB.pointStability,.75)
 assert.equal(stB.flaky.length,1)
 assert.equal(stB.flaky[0].id,'drift')
 assert.equal(stB.flaky[0].passed,2)
 const md=report(rows)
 assert.match(md,/全轮通过率 \(Pass\^N\)\|0\.0%\|50\.0%\|50\.0 个百分点/)
 assert.match(md,/稳定性波动预警（Flaky 题）[^]*Candidate \(B\) · `drift` · 2\/3 PASS · 覆盖率 50%–100%/)
})
test('legacy findings with only a shared identifier stay separate, while unsupported items are filtered',()=>{
 const runs=[
   {
     run:1,summary:'发现渠道越权和空泛建议',readPaths:['channel/OrderController.java','loan/LimitService.java'],
     findings:[
       {title:'订单详情水平越权',category:'渠道安全',severity:'P0',location:'channel/OrderController.java#queryDetail:L42',trigger:'用户A传用户B的orderNo',impact:'返回他人手机号与金额',suggestion:'按当前登录custId联合查询'},
       {title:'仅首轮注意到的日志问题',category:'隐性规格',severity:'P2',location:'loan/LimitService.java#apply',trigger:'异常分支打日志',impact:'缺少traceId',suggestion:'补充traceId'},
       {title:'建议加强校验',category:'其他',severity:'P2',location:'channel/OrderController.java',trigger:'',impact:''},
       {title:'捏造文件缺陷',category:'渠道安全',severity:'P1',location:'channel/GhostFilter.java#doFilter',trigger:'未传签名',impact:'绕过验签'}
     ],
     open_questions:['是否对历史渠道版本开启强制验签？'],
     affected_docs:['business/渠道订单查询.md']
   },
   {
     run:2,summary:'复核发现同一越权问题',readPaths:['channel/OrderController.java'],
     findings:[
       {title:'水平越权IDOR漏洞',category:'渠道安全',severity:'P1',location:'channel/OrderController.java#queryDetail:L45',trigger:'登录态A替换orderNo',impact:'泄漏客户敏感数据',suggestion:'校验归属'}
     ],
     open_questions:['是否对历史渠道版本开启强制验签？'],
     affected_docs:['business/渠道订单查询.md']
   },
   {
     run:3,summary:'第三轮未复现单轮日志项但命中越权',readPaths:['channel/OrderController.java'],
     findings:[
       {title:'订单接口缺少归属校验',category:'渠道安全',severity:'P0',location:'channel/OrderController.java#queryDetail',trigger:'伪造orderNo',impact:'越权查他人订单'}
     ]
   }
 ]
 const res=aggregateReviews(runs)
 assert.equal(res.highConfidence.length,0)
 assert.equal(res.singleRunNotice.length,4)
 assert.equal(res.filtered.length,2)
 assert.deepEqual(res.filtered.map(f=>f.reason),['incomplete_evidence','unverified_file'])
 assert.equal(res.consensusRate,0)
 const md=renderConsensusReport(res,{title:'渠道订单接口预审报告'})
 assert.match(md,/暂无跨轮共识/)
 assert.match(md,/证据闸门拦截记录/)
 assert.match(md,/评审采纳回填（会后 1 分钟填写）/)
})

test('empty or single reviews cannot establish consensus; two rounds need two votes',()=>{
 const finding={title:'过期结果',location:'Stats.java#load:L20',trigger:'更新后重开',impact:'返回旧结果'}
 const hit={readPaths:['Stats.java'],findings:[finding]}
 const empty={findings:[]}
 for(const runs of [[empty,empty,empty],[hit]]){
   const result=aggregateReviews(runs)
   assert.equal(result.consensusRate,null)
   assert.equal(result.highConfidence.length,0)
   assert.match(renderConsensusReport(result),/跨轮共识率 —/)
 }
 assert.equal(aggregateReviews([hit,empty]).highConfidence.length,0)
 assert.equal(aggregateReviews([hit,hit]).highConfidence.length,1)
 assert.throws(()=>aggregateReviews([{...hit,run:1},{...hit,run:1}]),/编号重复/)
})

test('distinct bugs in one method keep their own votes and check impact references',()=>{
 const a={title:'尾差丢失',location:'Loan.java#post:L10',trigger:'分期',impact:'少入账'}
 const b={title:'重复记账',location:'Loan.java#post:L40',trigger:'重跑',impact:'入账两次'}
 const run=(...findings)=>({readPaths:['Loan.java'],findings})
 const result=aggregateReviews([run(a,b),run({...b,title:'重跑入账两次'}),run({...b,impact:'未读取 Missing.java'})])
 assert.equal(result.highConfidence.length,0)
 assert.deepEqual(result.singleRunNotice.map(f=>f.title),['尾差丢失','重复记账','重跑入账两次'])
 assert.equal(result.filtered[0].reason,'unverified_file')
 const matching=aggregateReviews([run(a,b),run(b),run({...b,impact:'未读取 Missing.java'})])
 assert.deepEqual(matching.highConfidence.map(f=>[f.title,f.hits]),[['重复记账',2]])
 assert.deepEqual(matching.singleRunNotice.map(f=>f.title),['尾差丢失'])
})

test('cross-round category drift and nearby lines retain individual evidence',()=>{
 const entry=(line,category='正确性')=>({title:'重复写入',category,location:'Service.ts#save'+(line?':L'+line:''),trigger:'两个请求同时提交',impact:'生成两条记录'})
 const run=(...findings)=>({readPaths:['Service.ts'],findings})
 const r=aggregateReviews([run(entry(12)),run(entry(17,'可靠性')),run(entry(14))])
 assert.equal(r.highConfidence[0].hits,3)
 assert.deepEqual(r.highConfidence[0].variants.map(v=>[v.line,v.category]),[[12,'正确性'],[17,'可靠性'],[14,'正确性']])
 assert.equal(aggregateReviews([run(entry(12)),run(entry(18))]).highConfidence.length,1)
 assert.equal(aggregateReviews([run(entry(12)),run(entry(null))]).highConfidence.length,1)
 assert.equal(aggregateReviews([run(entry(12)),run({...entry(null),trigger:'空输入',impact:'解析失败'})]).highConfidence.length,0)
})
test('nearby independent findings in a single round never share a vote',()=>{
 const a={location:'Service.ts#save:L20',category:'正确性',title:'数据缺失',trigger:'更新',impact:'原值丢失'}
 const b={...a,location:'Service.ts#save:L22',title:'重复操作',trigger:'重试',impact:'执行两次'}
 const run=(...findings)=>({readPaths:['Service.ts'],findings})
 const r=aggregateReviews([run(a,b),run(b,a),run(a,b)])
 assert.deepEqual(r.highConfidence.map(g=>g.variants.map(v=>v.title)),[[a.title,a.title,a.title],[b.title,b.title,b.title]])
 assert.equal(aggregateReviews([run(a,a),run(a,a)]).highConfidence.length,2)
})

const flush={
 title:'Flush repeats a pending item',category:'正确性',severity:'P2',location:'lib/Buffer.ts#flush:L10',
 trigger:'Two flush calls share a pending item with batchSize == 0',
 mechanism:'flush reads pendingItem before clearing pendingItem',
 impact:'Queue receives the same pending item twice'
}
const review=(...findings)=>({readPaths:['lib/Buffer.ts'],findings})

test('same-line findings must agree independently on trigger, cause and effect',()=>{
 const disagreements=[
  {trigger:'Two flush calls share a pending item with batchSize == 1'},
  {trigger:'Two flush calls share a pending item with batchSize >= 0'},
  {mechanism:'flush creates two output entries from a pending item'},
  {mechanism:'flush does not read pendingItem before clearing pendingItem'},
  {impact:'Queue does not receive the same pending item twice'},
  {impact:'Queue loses the last pending item'},
 ]
 for(const different of disagreements){
  const result=aggregateReviews([review(flush),review({...flush,...different})])
  assert.equal(result.highConfidence.length,0,JSON.stringify(different))
  assert.deepEqual(result.singleRunNotice.map(f=>f.hits),[1,1])
 }
})

test('stronger common evidence wins over an exact-line candidate',()=>{
 const near={...flush,mechanism:'flush reads pendingItem before clearing its slot'}
 const far={...flush,location:'lib/Buffer.ts#flush:L120'}
 const later={...flush,location:'lib/Buffer.ts#flush:L40',category:'可靠性',severity:'P1'}
 const result=aggregateReviews([
  {round:7,...review(near,far)},
  {run:8,...review(flush)},
  {run:9,...review(later)},
 ])
 assert.equal(result.highConfidence.length,1)
 assert.equal(result.highConfidence[0].hits,3)
 assert.equal(result.highConfidence[0].severity,'P1')
 assert.deepEqual(result.highConfidence[0].variants.map(v=>[v.run,v.index,v.line,v.category]),[
  [7,1,120,'正确性'],[8,0,10,'正确性'],[9,0,40,'可靠性'],
 ])
 assert.equal(result.singleRunNotice[0].variants[0].index,0)
 assert.match(renderConsensusReport(result),/3\/3 轮命中[^]*第 7 轮 `lib\/Buffer.ts#flush:L120`/)
})

test('a legacy title can supply a matching cause',()=>{
 const old={...flush,title:flush.mechanism,mechanism:undefined}
 assert.equal(aggregateReviews([review(old),review(flush)]).highConfidence[0].hits,2)
 assert.equal(aggregateReviews([review(old)],{requireMechanism:true}).filtered[0].reason,'missing_mechanism')
})

test('mechanism references must be read and question details remain visible',()=>{
 const finding={...flush,mechanism:'lib/Queue.mjs appends before the pending flag is cleared'}
 const question={location:'Clause 2',question:'Should pending entries expire?'}
 const a={...review(finding),readPaths:['lib/Buffer.ts','lib/Queue.mjs'],open_questions:[
  {...question,evidence_needed:'Retention policy'},
  {...question,check:'Read the policy'},
 ]}
 const b={...review(finding),open_questions:[{...question,check:'Confirm the default with the owner'}]}
 const c=review({...flush,location:'Clause 2'})
 const result=aggregateReviews([a,b,c],{prompt:'Review lib/Buffer.ts and lib/Queue.mjs'})
 assert.equal(result.highConfidence.length,0)
 assert.equal(result.singleRunNotice[0].hits,1)
 assert.deepEqual(result.filtered.map(f=>[f.reason,f.files]),[
  ['unverified_file',['lib/Queue.mjs']],['missing_read_evidence',undefined],
 ])
 assert.equal(result.openQuestions[0].hits,2)
 assert.equal(result.openQuestions[0].variants.length,3)
 assert.match(renderConsensusReport(result),/所缺证据：Retention policy[^]*最小验证动作：Read the policy[^]*Confirm the default with the owner/)
})

test('read evidence supports original file paths and explicit requirement clauses',()=>{
 const path='lib/缓冲区.custom'
 const finding={...flush,location:`${path}#flush:L19`}
 assert.equal(aggregateReviews([{readPaths:[path],findings:[finding]}]).singleRunNotice.length,1)
 assert.deepEqual(aggregateReviews([review(finding)]).filtered[0].files,[path])

 const clause={...flush,location:'Clause 2'}
 const fromDoc=aggregateReviews([{readPaths:['spec/requirements.md'],findings:[clause]}])
 assert.equal(fromDoc.singleRunNotice.length,1)
 const fromPrompt=aggregateReviews([{findings:[clause]}],{prompt:'Clause 2: A pending entry expires after one retry.'})
 assert.equal(fromPrompt.singleRunNotice.length,1)
 assert.equal(aggregateReviews([{findings:[clause]}],{prompt:'Review Clause 2'}).filtered[0].reason,'missing_read_evidence')
})

test('Chinese cross-round paraphrases with incidental counts or synonymous negation still form consensus while unrelated same-line bugs stay split',()=>{
 const r1={
  readPaths:['lib/client.js'],
  findings:[{
   title:'查询超时后通道未发布异步事件',category:'可靠性',severity:'P1',
   location:'lib/client.js#query:L60',
   trigger:'配置 query_timeout 且查询超时触发定时回调',
   mechanism:'超时分支直接调用原始回调，绕过了外层包装的通道发布逻辑（见 L60-L65）',
   impact:'通道只发布 start/end，永远不会发布 asyncStart、error 或 asyncEnd 事件',
  }],
 }
 const r2={
  readPaths:['lib/client.js'],
  findings:[{
   title:'超时回调遗漏通道异常与结束事件',category:'可靠性',severity:'P1',
   location:'lib/client.js#query:L63',
   trigger:'启用 query_timeout 发生读超时触发回调',
   mechanism:'超时处理提前保存并执行未包装的原始回调，跳过通道事件发布逻辑',
   impact:'订阅方只收到 start/end，丢失 asyncStart、error 和 asyncEnd 事件',
  }],
 }
 const r3={
  readPaths:['lib/client.js'],
  findings:[{
   title:'连接池配置项为空导致启动崩溃',category:'正确性',severity:'P2',
   location:'lib/client.js#query:L60',
   trigger:'初始化传入空对象且未配置连接池上限',
   mechanism:'构造函数读取 max 属性时直接对 undefined 做除法运算',
   impact:'进程启动阶段抛出 TypeError 并退出',
  }],
 }
 const merged=aggregateReviews([r1,r2,r3],{requireMechanism:true})
 assert.equal(merged.highConfidence.length,1)
 assert.equal(merged.highConfidence[0].hits,2)
 assert.deepEqual(merged.highConfidence[0].variants.map(v=>v.run),[1,2])
 assert.equal(merged.singleRunNotice.length,1)
 assert.equal(merged.singleRunNotice[0].variants[0].run,3)
})
