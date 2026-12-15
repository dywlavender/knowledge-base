import {spawn} from 'node:child_process'
import {mkdtemp,readFile,writeFile,realpath,rm,mkdir} from 'node:fs/promises'
import {join,resolve,relative,basename,dirname,isAbsolute} from 'node:path'
import {existsSync,readFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {fileURLToPath} from 'node:url'
import {parseArgs} from 'node:util'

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
 steps:'工具步数',search:'盲搜步数',errors:'工具错误',missing:'文件缺失',input:'输入 Token',output:'输出 Token',ms:'耗时 ms'}
export function summarize(rows){
 return Object.fromEntries(Object.keys(labels).map(k=>{
   const values=rows.map(r=>r[k]).filter(Number.isFinite)
   return [k,values.length?mean(values):null]
 }))
}
export function report(rows){
 const side=(name,id)=>rows.filter(r=>r.side===name&&(!id||r.id===id))
 const a=summarize(side('A')),b=summarize(side('B'))
 const lines=['# 知识底座 A/B 回归评测','','|指标|Baseline|Candidate|差值|相对变化|','|---|---:|---:|---:|---:|']
 for(const [key,label] of Object.entries(labels)){
   const percent=Object.keys(labels).indexOf(key)<5
   const fmt=n=>n==null?'—':percent?(100*n).toFixed(1)+'%':n.toFixed(2)
   const delta=a[key]==null||b[key]==null?null:b[key]-a[key]
   lines.push(['',label,fmt(a[key]),fmt(b[key]),delta===null?'—':percent?(delta*100).toFixed(1)+' 个百分点':fmt(delta),delta!==null&&a[key]?(delta/a[key]*100).toFixed(1)+'%':'—',''].join('|'))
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

// npm's Windows launcher is a .cmd file. Start its JS entry without a shell.
function launcher(bin) {
  if(process.platform!=='win32'||/\.exe$/i.test(bin))return [bin]
  const dirs=bin==='dsh'?process.env.PATH.split(';'):[dirname(resolve(bin))]
  for(const dir of dirs){
    if(existsSync(join(dir,'dsh.exe')))return [join(dir,'dsh.exe')]
    for(const modules of [join(dir,'node_modules'),resolve(dir,'..')]){
      const pkg=join(modules,'@deepseek-ai','dsh','package.json')
      if(!existsSync(pkg))continue
      const {bin:entry}=JSON.parse(readFileSync(pkg,'utf8'))
      return [process.execPath,resolve(dirname(pkg),typeof entry==='string'?entry:entry.dsh)]
    }
  }
  throw Error('找不到 npm 安装的 DSH，请指定 --dsh-bin')
}

async function headless(cwd,roots,question,judge,opts){
 const home=await mkdtemp(join(tmpdir(),'kb-dsh-'))
 try {
   const patch=join(home,'readonly.yml')
   const layers=[
    {id:'sandbox-policy',config:{mode:'read-only'}},
    {id:'permission',config:{defaultPreset:'read-only'}},
    {id:'tool-fs',config:{write:false,edit:false,readImage:false}},
    {id:'skill-filesystem',config:{includeDefaultRoots:false,customSkillDirs:roots}},
    {insert:[{id:'kb-eval-readonly',name:join(here,'readonly.mjs').replaceAll('\\','/')}]}
   ]
   await writeFile(patch,JSON.stringify(layers),{mode:0o600})
   const args=['headless',...(opts.model?['--patch',resolve(opts.model)]:[]),'--patch',patch,'--json','-']
   const env={...process.env,DSH_HOME:home,DSH_PERMISSION_MODE:'read-only',KB_READ_ROOTS:JSON.stringify([cwd,...roots]),KB_JUDGE:judge?'1':'0'}
   for(const k of Object.keys(env)) if(/^WF_|^WORKFOLLOW_DSH_/.test(k))delete env[k]
   const trace={calls:[],answer:'',input:null,output:null}
   const start=Date.now()
   await new Promise((ok,fail)=>{
     const [exe,...prefix]=launcher(opts.bin)
     const child=spawn(exe,[...prefix,...args],{cwd,env,windowsHide:true,stdio:['pipe','pipe','pipe']})
     let pending='',completed=false,timedOut=false,error
     const timer=setTimeout(()=>{timedOut=true;child.kill('SIGKILL')},opts.timeout*1000)
     const calls=new Map()
     function event(e){
       if(e.type==='tool_call'){
         const a=e.input??{},raw=a.file_path??a.path
         const call={tool:e.tool,ok:false}
         if(raw){
           const file=resolve(cwd,a.repo??'.',raw)
           const root=roots.find(dir=>{const r=relative(dir,file);return !isAbsolute(r)&&!r.startsWith('..')})??cwd
           const path=norm(relative(root,file))
           call.path=isAbsolute(path)||path.startsWith('..')||/^[a-z]:/i.test(path)?'[outside]':path
         }
         if(e.tool==='skill')call.skill=a.name??a.skill
         calls.set(e.callId,call)
         trace.calls.push(call)
       } else if(e.type==='tool_result'&&calls.has(e.callId)){
         const call=calls.get(e.callId)
         call.ok=e.status==='completed'
         call.missing=!call.ok&&/FS_NOT_FOUND|ENOENT|not found|does not exist/i.test(e.result)
       } else if(e.phase==='step_end'&&e.usage){
         const inTok=e.usage.inputTokens ?? (e.usage.uncachedInputTokens!=null||e.usage.cacheReadTokens!=null||e.usage.cacheWriteTokens!=null
           ? (e.usage.uncachedInputTokens??0)+(e.usage.cacheReadTokens??0)+(e.usage.cacheWriteTokens??0) : null)
         const outTok=e.usage.outputTokens ?? null
         if(Number.isFinite(inTok)) trace.input=(trace.input??0)+inTok
         if(Number.isFinite(outTok)) trace.output=(trace.output??0)+outTok
       } else if(e.phase==='turn_end')completed=e.reason?.kind==='completed'
       else if(e.type==='final')trace.answer=e.text
       else if(e.type==='error')error='DSH 执行失败，请核对模型配置和 headless 版本'
     }
     child.stdout.setEncoding('utf8')
     child.stdout.on('data',data=>{
       const lines=(pending+data).split('\n')
       pending=lines.pop()
       for(const line of lines)if(line.trim())try{event(JSON.parse(line))}catch{error='无法解析 DSH 事件'}
     })
     child.stderr.resume()
     child.on('error',fail)
     child.on('close',code=>{
       clearTimeout(timer)
       if(timedOut||error||code||!completed||!trace.answer)fail(Error(timedOut?'单题超时':error||'DSH 没有正常完成，请检查模型环境变量、CLI 和 patch'))
       else ok()
     })
     child.stdin.on('error',()=>{})
     child.stdin.end(question)
   })
   trace.ms=Date.now()-start
   return trace
 } finally {await rm(home,{recursive:true,force:true})}
}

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
