// Mounted only in the temporary headless profile.
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { realpathSync } from 'node:fs'
import { isAbsolute, relative, resolve } from 'node:path'

export const name='kb-eval-readonly'
export const inject=['tools']
const git=promisify(execFile)
const roots=JSON.parse(process.env.KB_READ_ROOTS)
function inside(root,target) {
  const rel=relative(root,target)
  return !isAbsolute(rel) && !rel.startsWith('..') && !/(^|[\\/])(\.git|\.env[^\\/]*|\.secrets)([\\/]|$)/i.test(rel)
}
const commands={
  list_branches:()=>['branch','-a','--no-color'],
  tree:a=>['ls-tree','-r','--name-only',a.ref||'HEAD','--',a.path||'.'],
  diff:a=>['diff','--no-ext-diff','--no-textconv',a.ref||'HEAD',a.base||'HEAD','--',a.path||'.'],
  grep:a=>['grep','-n','-F','-e',a.pattern,a.ref||'HEAD','--',a.path||'.'],
  read:a=>['show','--no-textconv',(a.ref||'HEAD')+':'+a.path],
}
export function apply(ctx) {
  const allowed=new Set(process.env.KB_JUDGE==='1'?[]:['read','glob','grep','skill'])
  if(allowed.size) for(const [key,command] of Object.entries(commands)) {
    const name='wf_git_'+key
    allowed.add(name)
    const string={type:'string'}
    ctx.tools.register({name,description:'Local read-only git '+key+' (repo relative to workspace, no fetch)',
      parameters:{type:'object',properties:{path:string,ref:string,base:string,repo:string,pattern:string},
        required:key==='read'?['path']:key==='grep'?['pattern']:[],additionalProperties:false},
      output:{schema:{type:'object',additionalProperties:true},render:(_,r)=>[{type:'text',text:r.text}]},
      async execute(a){
        const cwd=realpathSync(resolve(a.repo||'.'))
        if(!inside(roots[0],cwd)||!inside(cwd,resolve(cwd,a.path||'.'))||[a.ref,a.base].some(ref=>ref&&!/^[\w][\w./-]*$/.test(ref))) throw Error('invalid git query')
        const opts={cwd,timeout:10000,maxBuffer:1024*1024,env:{...process.env,GIT_OPTIONAL_LOCKS:'0',GIT_NO_LAZY_FETCH:'1',GIT_LITERAL_PATHSPECS:'1'}}
        const top=(await git('git',['rev-parse','--show-toplevel'],opts)).stdout.trim()
        if(!inside(roots[0],realpathSync(top))) throw Error('outside repository')
        return {text:(await git('git',command(a),opts)).stdout.slice(0,64000)}
      }})
  }
  ctx.on('agent/created',({agent})=>{
    const tools=agent.ctx.tools
    tools.restrict({allow:[...allowed]})
  },{global:true})
  ctx.tools.guard(exec=>{
    if(!allowed.has(exec.name)) return 'Read-only evaluation'
    if(['read','glob','grep'].includes(exec.name)){
      const target=resolve(exec.arguments.file_path||exec.arguments.path||'.')
      if(!roots.some(root=>inside(root,target)))return 'Outside workspace'
      try {if(!roots.some(root=>inside(root,realpathSync(target))))return 'Outside workspace'} catch { /* Native read returns missing-file error. */ }
    }
  })
}
