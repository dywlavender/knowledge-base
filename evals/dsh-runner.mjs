import {spawn} from 'node:child_process'
import {mkdtemp,writeFile,rm} from 'node:fs/promises'
import {join,resolve,relative,dirname,isAbsolute} from 'node:path'
import {existsSync,readFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {fileURLToPath} from 'node:url'

const here=dirname(fileURLToPath(import.meta.url))
const norm=s=>String(s??'').replaceAll('\\','/').replace(/^\.\//,'')

// npm's Windows launcher is a .cmd file. Start its JS entry without a shell.
export function resolveDshLauncher(bin){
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

export async function runHeadless(cwd,roots,prompt,opts={}){
  const prefixName=opts.homePrefix||'kb-dsh-'
  const home=await mkdtemp(join(tmpdir(),prefixName))
  try{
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
    const env={
      ...process.env,
      DSH_HOME:home,
      DSH_PERMISSION_MODE:'read-only',
      KB_READ_ROOTS:JSON.stringify([cwd,...roots]),
      KB_JUDGE:opts.judge?'1':'0',
    }
    for(const k of Object.keys(env))if(/^WF_|^WORKFOLLOW_DSH_/.test(k))delete env[k]
    const trace={calls:[],readPaths:[],answer:'',input:null,output:null}
    const start=Date.now()
    await new Promise((ok,fail)=>{
      const [exe,...prefix]=resolveDshLauncher(opts.bin||'dsh')
      const child=spawn(exe,[...prefix,...args],{cwd,env,windowsHide:true,stdio:['pipe','pipe','pipe']})
      let pending='',completed=false,timedOut=false,error
      const timer=setTimeout(()=>{timedOut=true;child.kill('SIGKILL')},(opts.timeout??180)*1000)
      const calls=new Map()
      function event(e){
        if(e.type==='tool_call'){
          const a=e.input??{},raw=a.file_path??a.path
          const call={tool:e.tool,ok:false}
          if(raw){
            const file=resolve(cwd,a.repo??'.',raw)
            const root=roots.find(dir=>{const r=relative(dir,file);return !isAbsolute(r)&&!r.startsWith('..')})??cwd
            const p=norm(relative(root,file))
            call.path=isAbsolute(p)||p.startsWith('..')||/^[a-z]:/i.test(p)?'[outside]':p
          }
          if(e.tool==='skill')call.skill=a.name??a.skill
          calls.set(e.callId,call)
          trace.calls.push(call)
        } else if(e.type==='tool_result'&&calls.has(e.callId)){
          const call=calls.get(e.callId)
          call.ok=e.status==='completed'
          call.missing=!call.ok&&/FS_NOT_FOUND|ENOENT|not found|does not exist/i.test(e.result)
          if(call.ok&&['read','wf_git_read'].includes(call.tool)&&call.path&&call.path!=='[outside]'){
            trace.readPaths.push(call.path)
          }
        } else if(e.phase==='step_end'&&e.usage){
          const inTok=e.usage.inputTokens ?? (e.usage.uncachedInputTokens!=null||e.usage.cacheReadTokens!=null||e.usage.cacheWriteTokens!=null
            ? (e.usage.uncachedInputTokens??0)+(e.usage.cacheReadTokens??0)+(e.usage.cacheWriteTokens??0) : null)
          const outTok=e.usage.outputTokens ?? null
          if(Number.isFinite(inTok))trace.input=(trace.input??0)+inTok
          if(Number.isFinite(outTok))trace.output=(trace.output??0)+outTok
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
        if(timedOut||error||code||!completed||!trace.answer){
          fail(Error(timedOut?(opts.timeoutMessage||'单轮执行超时'):error||'DSH 没有正常完成，请检查模型环境变量、CLI 和 patch'))
        } else ok()
      })
      child.stdin.on('error',()=>{})
      child.stdin.end(prompt)
    })
    trace.ms=Date.now()-start
    return trace
  } finally {await rm(home,{recursive:true,force:true})}
}
