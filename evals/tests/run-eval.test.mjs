import test from 'node:test'
import assert from 'node:assert/strict'
import {score,summarize,report} from '../run-eval.mjs'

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
 const rows=[{...good,side:'A'},{...bad,side:'B'},{...bad,id:'win',side:'A'},{...good,id:'win',side:'B'}]
 assert.equal(summarize(rows).pass,.5)
 const md=report(rows)
 assert.match(md,/退化预警[^]*### loan[^]*提升案例[^]*### win/)
 assert.match(md,/百分点/)
})
