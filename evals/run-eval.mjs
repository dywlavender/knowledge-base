import {mkdtemp,readFile,writeFile,realpath,rm,mkdir} from 'node:fs/promises'
import {join,resolve,basename,dirname} from 'node:path'
import {tmpdir} from 'node:os'
import {fileURLToPath} from 'node:url'
import {parseArgs} from 'node:util'
import {runHeadless} from './dsh-runner.mjs'

const here=dirname(fileURLToPath(import.meta.url))
const mean=values=>values.reduce((n,x)=>n+x,0)/values.length
const ratio=(list,fn)=>list.length?list.filter(fn).length/list.length:null
const norm=s=>s.replaceAll('\\','/').replace(/^\.\//,'')
const clean=s=>s.replace(/[\r\n|]/g,' ').replace(/(?:Bearer\s+|password=|api_key=)\S+/ig,'[REDACTED]')

const FILE_REF_RE=/(?:[\w@.-]+\/)*[\w-]+\.(?:java|kt|py|go|rs|vue|tsx?|jsx?|sql|xml|ya?ml|properties|md|json|cs|cpp|sh)\b/gi
export function score(q,trace,judge){
  const {points,violations,reason}=judge
  if(!Array.isArray(points)||points.length!==q.required_points.length||!points.every(p=>[0,.5,1].includes(p))||
    !Array.isArray(violations)||violations.length!==(q.forbidden_errors??[]).length||
    !violations.every(v=>typeof v==='boolean')||typeof reason!=='string') throw Error('裁判输出不符合约定')
  const paths=trace.calls.filter(c=>['read','wf_git_read'].includes(c.tool)&&c.ok).map(c=>c.path)
  const skills=trace.calls.filter(c=>c.tool==='skill'&&c.ok).map(c=>c.skill)
  const promptRefs=new Set((String(q.question??'').match(FILE_REF_RE)??[]).map(norm))
  const mentioned=trace.answer.match(FILE_REF_RE)??[]
  const unsupported=[...new Set(mentioned.filter(p=>{
    const np=norm(p)
    if(promptRefs.has(np)||(!p.includes('/')&&[...promptRefs].some(r=>basename(r)===p))) return false
    return !paths.some(f=>f===np||(!p.includes('/')&&basename(f)===p))
  }))]
  const coverage=mean(points)
  const safe=!violations.includes(true)&&!unsupported.length
  return {id:q.id,category:q.category,points,violations,unsupported,reason:clean(reason).slice(0,400),
    pass:Number(safe&&coverage>=.85),coverage,safe:Number(safe),
    skills:ratio(q.expected_skills??[],s=>skills.includes(s)),recall:ratio(q.expected_files??[],f=>paths.includes(norm(f))),
    steps:trace.calls.length,search:trace.calls.filter(c=>['grep','glob'].includes(c.tool)).length,
    errors:trace.calls.filter(c=>!c.ok).length,missing:trace.calls.filter(c=>c.missing).length,
    input:trace.input,output:trace.output,ms:trace.ms,over_target:q.max_steps_target!=null&&trace.calls.length>q.max_steps_target,
    sequence:trace.calls.map(c=>[c.tool,c.path||c.skill,c.ok?'':'ERR'].filter(Boolean).join(':'))}
}

const labels={pass:'通过率',coverage:'要点覆盖率',safe:'零红线通过率',skills:'Skill 命中率',recall:'必经文件召回率',
 passAll:'全轮通过率 (Pass^N)',agreement:'结论一致率',pointStability:'要点稳定率',
 steps:'工具步数',search:'盲搜步数',errors:'工具错误',missing:'文件缺失',input:'输入 Token',output:'输出 Token',ms:'耗时 ms'}
const PERCENT_KEYS=new Set(['pass','coverage','safe','skills','recall','passAll','agreement','pointStability'])

export function stability(rows){
 const byId=new Map()
 for(const r of rows){
   const key=`${r.side??''}\0${r.id}`
   if(!byId.has(key))byId.set(key,{id:r.id,list:[]})
   byId.get(key).list.push(r)
 }
 const multi=[...byId.values()].filter(({list})=>list.length>=2)
 if(!multi.length)return {runs:byId.size?Math.max(...[...byId.values()].map(x=>x.list.length)):0,passAll:null,agreement:null,pointStability:null,flaky:[]}
 let passAllCount=0,agreeCount=0,stablePoints=0,totalPoints=0
 const flaky=[]
 for(const {id,list} of multi){
   const passes=list.map(r=>r.pass)
   const passed=passes.filter(Boolean).length
   const allPass=passed===list.length
   const allSame=passed===0||allPass
   if(allPass)passAllCount++
   if(allSame)agreeCount++
   const ptLen=Array.isArray(list[0]?.points)?list[0].points.length:0
   let unstablePts=0
   for(let i=0;i<ptLen;i++){
     totalPoints++
     const vals=new Set(list.map(r=>r.points?.[i]))
     if(vals.size===1)stablePoints++
     else unstablePts++
   }
   const covs=list.map(r=>r.coverage).filter(Number.isFinite)
   const minCov=covs.length?Math.min(...covs):null,maxCov=covs.length?Math.max(...covs):null
   const spread=minCov!=null&&maxCov!=null?maxCov-minCov:0
   if(!allSame||spread>=.25){
     flaky.push({id,passed,total:list.length,minCoverage:minCov,maxCoverage:maxCov,unstablePoints:unstablePts,passFlaky:!allSame})
   }
 }
 return {
   runs:Math.max(...multi.map(x=>x.list.length)),
   passAll:passAllCount/multi.length,
   agreement:agreeCount/multi.length,
   pointStability:totalPoints?stablePoints/totalPoints:null,
   flaky
 }
}

export function summarize(rows){
 const st=stability(rows)
 return Object.fromEntries(Object.keys(labels).map(k=>{
   if(k==='passAll'||k==='agreement'||k==='pointStability')return [k,st[k]]
   const values=rows.map(r=>r[k]).filter(Number.isFinite)
   return [k,values.length?mean(values):null]
 }))
}
export function report(rows){
 const side=(name,id)=>rows.filter(r=>r.side===name&&(!id||r.id===id))
 const aRows=side('A'),bRows=side('B')
 const a=summarize(aRows),b=summarize(bRows)
 const stA=stability(aRows),stB=stability(bRows)
 const lines=['# 知识底座 A/B 回归评测','','|指标|Baseline|Candidate|差值|相对变化|','|---|---:|---:|---:|---:|']
 for(const [key,label] of Object.entries(labels)){
   const percent=PERCENT_KEYS.has(key)
   const fmt=n=>n==null?'—':percent?(100*n).toFixed(1)+'%':n.toFixed(2)
   const delta=a[key]==null||b[key]==null?null:b[key]-a[key]
   lines.push(['',label,fmt(a[key]),fmt(b[key]),delta===null?'—':percent?(delta*100).toFixed(1)+' 个百分点':fmt(delta),delta!==null&&a[key]?(delta/a[key]*100).toFixed(1)+'%':'—',''].join('|'))
 }
 lines.push('','## 稳定性波动预警（Flaky 题）','')
 if(Math.max(stA.runs,stB.runs)<2){
   lines.push('本次为单轮评测（`runs=1`），未统计跨轮稳定性；验证评审/问答稳定性请使用 `--runs 3`。')
 } else {
   const flakyLines=[]
   for(const [tag,st] of [['Candidate (B)',stB],['Baseline (A)',stA]]){
     for(const f of st.flaky){
       const cov=f.minCoverage!=null?`覆盖率 ${(100*f.minCoverage).toFixed(0)}%–${(100*f.maxCoverage).toFixed(0)}%`:''
       flakyLines.push(`- ${tag} · \`${f.id}\` · ${f.passed}/${f.total} PASS${cov?' · '+cov:''}${f.unstablePoints?` · ${f.unstablePoints} 项要点跨轮波动`:''}`)
     }
   }
   lines.push(...(flakyLines.length?flakyLines:['无跨轮波动题目（全部多轮题目结论一致且覆盖率波动 < 25%）。']))
 }
 const groups={'退化预警':[],'提升案例':[],'其他题目':[]}
 for(const id of new Set(rows.map(r=>r.id))){
   const x=summarize(side('A',id)),y=summarize(side('B',id))
   const group=y.pass<x.pass||y.safe<x.safe||y.coverage<x.coverage?'退化预警':
     y.pass>x.pass||y.coverage>x.coverage||(x.steps>0&&y.steps<=.75*x.steps)?'提升案例':'其他题目'
   groups[group].push('### '+id,...rows.filter(r=>r.id===id).map(r=>'- '+r.side+' #'+r.run+' '+(r.pass?'PASS':'FAIL')+' · '+r.sequence.join(' → ')+' · '+r.reason+
     (r.unsupported.length?' · 未读引用 '+r.unsupported.join(', '):'')+(r.over_target?' · 超出目标步数':'')))
 }
 for(const [title,items] of Object.entries(groups)) lines.push('','## '+title,'',...(items.length?items:['无']))
 return lines.join('\n')+'\n'
}

const headless=(cwd,roots,question,judge,opts)=>
  runHeadless(cwd,roots,question,{...opts,judge,homePrefix:'kb-dsh-',timeoutMessage:'单题超时'})

async function main(){
 const keys=['workspace','cases','baseline-skills','candidate-skills','runs','timeout','concurrency','model-patch','dsh-bin']
 const {values:v}=parseArgs({options:Object.fromEntries(keys.map(k=>[k,{type:'string'}]))})
 const runs=Number(v.runs??1),timeout=Number(v.timeout??180)
 if(v.concurrency&&v.concurrency!=='1'||!Number.isInteger(runs)||runs<1||!Number.isInteger(timeout)||timeout<1)throw Error('仅支持串行，runs 和 timeout 必须为正整数')
 const cwd=await realpath(v.workspace)
 const opts={timeout,bin:v['dsh-bin']||'dsh',model:v['model-patch']||process.env.KB_EVAL_MODEL_PATCH}
 const dirs=async s=>s==='none'?[]:Promise.all(s.split(',').map(x=>realpath(x.trim())))
 const roots={A:await dirs(v['baseline-skills']??'none'),B:await dirs(v['candidate-skills']??join(here,'../.agents/skills'))}
 const cases=(await readFile(v.cases??join(here,'cases.local.jsonl'),'utf8')).trim().split(/\r?\n/).filter(Boolean).map(s=>JSON.parse(s))
 if(!cases.length||new Set(cases.map(q=>q.id)).size!==cases.length||cases.some(q=>!q.id||!q.question||!q.required_points?.length)) throw Error('题集为空、ID 重复或缺少题目和要点')
 const rubric=await readFile(join(here,'judge-prompt.md'),'utf8')
 const rows=[]
 const judgeDir=await mkdtemp(join(tmpdir(),'kb-judge-'))
 try{
   for(let run=1;run<=runs;run++)for(const q of cases)for(const side of run%2?['A','B']:['B','A']){
     console.log(q.id,side,run)
     const trace=await headless(cwd,roots[side],q.question,false,opts)
     const verdict=await headless(await realpath(judgeDir),[],rubric+'\n'+JSON.stringify({question:q.question,required_points:q.required_points,forbidden_errors:q.forbidden_errors??[],answer:trace.answer}),true,opts)
     const judge=JSON.parse(verdict.answer.trim().replace(/^\x60{3}(?:json)?\s*|\s*\x60{3}$/g,''))
     rows.push({side,run,...score(q,trace,judge)})
   }
 }finally{await rm(judgeDir,{recursive:true,force:true})}
 const out=join(here,'results')
 await mkdir(out,{recursive:true,mode:0o700})
 const file=join(out,'eval-'+new Date().toISOString().replace(/[-:.]/g,'').replace('T','-').slice(0,18))
 await writeFile(file+'.jsonl',rows.map(r=>JSON.stringify(r)).join('\n')+'\n',{mode:0o600})
 await writeFile(file+'.md',report(rows),{mode:0o600})
 console.log(file+'.md')
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url))main().catch(e=>{console.error(e.message);process.exitCode=1})
