import {readFile,writeFile,realpath,mkdir} from 'node:fs/promises'
import {join,resolve,basename,dirname} from 'node:path'
import {fileURLToPath} from 'node:url'
import {parseArgs} from 'node:util'
import {runHeadless} from './dsh-runner.mjs'

const here=dirname(fileURLToPath(import.meta.url))
const norm=s=>String(s??'').trim().replaceAll('\\','/').replace(/^\.\//,'')
const FILE_REF_RE=/(?:[\w@.-]+\/)*[\w@.-]+\.(?:java|kt|py|go|rs|vue|[cm]?[jt]sx?|sql|xml|ya?ml|properties|md|json|cs|c|h|cpp|sh|txt|toml|ini)\b/gi
const SEV_RANK={P0:0,CRITICAL:0,HIGH:1,P1:1,MEDIUM:2,P2:2,LOW:3,P3:3}
const clean=s=>String(s??'').replace(/[\r\n]+/g,' ').replace(/(?:Bearer\s+|password=|pwd=|token=|secret=|api_key=)\S+/ig,'[REDACTED]').trim()

const JSON_CONTRACT=`
你正在执行高风险只读预审。必须严格依据你实际读取到的代码、文档或需求输出，不得编造未读取的文件路径。
每条缺陷必须写清具体位置（location）、具体触发输入/场景（trigger）、发生错误的代码行为及因果机制（mechanism）、可观察后果（impact）。缺一不报。
先核对变更目的和原有契约。预期行为没有证据时写入 open_questions。同一方法内的不同缺陷分条列出，并定位到各自触发错误的改动行。
最后仅输出一个 JSON 对象，不要附加额外解释：
{
  "summary": "一句话总结本次评审核心结论",
  "findings": [
    {
      "title": "简短缺陷标题",
      "category": "需求漏实现 | 渠道安全 | 隐性规格 | 常见坑 | 批量风险 | 其他",
      "severity": "P0 | P1 | P2",
      "location": "应用/路径#符号:L改动行号 或 需求条款编号",
      "trigger": "具体触发输入、状态或并发时序",
      "mechanism": "实际发生的错误行为与导致后果的因果链，注明已读取的辅助文件（如有）",
      "impact": "可观察的错误后果",
      "suggestion": "修复与验收判定方式"
    }
  ],
  "open_questions": [{"location": "条款或位置", "question": "需要确认的问题", "evidence_needed": "缺少的证据（可选）", "check": "最小验证动作（可选）"}],
  "affected_docs": ["需要同步更新的知识文档相对路径"]
}`.trim()

function fileReferences(value){
  return [...new Set((norm(value).match(FILE_REF_RE)??[]).map(norm))]
}

function parseLocation(location,readPaths){
  const normalized=norm(location)
  const suffix=normalized.match(/:L?(\d+)(?:-L?\d+)?$/i)
  const target=suffix?normalized.slice(0,suffix.index):normalized
  const [name,symbol]=target.split('#',2)
  const path=name.trim()
  const file=readPaths.has(path)||symbol||suffix||path.includes('/')||fileReferences(path).includes(path)?path:null
  const key=file?(symbol?`${file}#${symbol.trim()}`:normalized):target.toLowerCase()
  return {file,key,line:Number(suffix?.[1])||null}
}

function unverifiedFiles(files,readPaths){
  return files.filter(file=>!readPaths.has(file)&&(
    file.includes('/')||[...readPaths].filter(path=>basename(path)===file).length!==1
  ))
}

const CLAUSE=/^(?:\d+(?:\.\d+)+|(?:条款|需求(?:条款)?|第|req(?:uirement)?|clause|section)\s*[-#:]?\s*[\d一二三四五六七八九十][\w.章节条款-]*|[A-Z]+-\d+)$/i

function hasClauseEvidence(location,readPaths,prompt){
  if(!CLAUSE.test(location))return false
  return [...readPaths].some(path=>/\.(?:md|txt|rst|adoc)$/i.test(path))||String(prompt??'').split(/\r?\n/).some(line=>{
    const text=line.trim().replace(/^(?:#{1,6}|[-*])\s+/,'')
    return text.toLowerCase().startsWith(location.toLowerCase())&&/^\s*[:：]\s*\S/.test(text.slice(location.length))
  })
}

const segmenter=new Intl.Segmenter('zh',{granularity:'word'})
const COMMON_WORDS=new Set('a an and as at be by for from has in into is it may of on or that the then to when while will with 的 了 在 时 后 前 会 将 被 和 与 并 且 因为 所以 导致 造成 出现 发生 情况 问题'.split(' '))
const NEGATION=/\b(?:no|not|never|without|cannot|missing|absent|disabled?|denied|fails?|unless|skip(?:s|ped)?)\b|n't\b|!=|不|未|没有|无法|无效|无须|缺少|缺失|拒绝|禁用|停用|关闭|失败|跳过|绕过/iu
const NEGATION_STRIP=/\b(?:does\s+not|do\s+not|did\s+not|will\s+not|can\s+not|cannot|not|never|no|without)\b|n't\b|不再|不会|不能|没有|未|不/giu
const EFFECT_DUPLICATE=/\b(?:twice|duplicate[ds]?|repeat(?:s|ed|ing)?|double[ds]?)\b|重复|两次|多记|多算|双倍/iu
const EFFECT_LOSS=/\b(?:loses?|lost|drops?|dropped|omits?|omitted|skips?|skipped)\b|丢失|漏掉|遗漏|少记|少算|清空/iu
const VAR_CONDITION=/\b([a-z_][a-z0-9_]*)\s*(===?|!==?|>=|<=|>|<)\s*([\w.+-]+)/gi

function tokenizeTerms(value){
  const terms=new Map()
  for(const part of value.match(/[a-z_][a-z0-9_]*|\d+(?:\.\d+)?|[\p{Script=Han}]+/gu)??[]){
    if(!/^\p{Script=Han}/u.test(part)){
      if(!COMMON_WORDS.has(part))terms.set(part,1)
      continue
    }
    for(const {segment} of segmenter.segment(part))if(!COMMON_WORDS.has(segment))terms.set(segment,1)
    for(let i=1;i<part.length;i++){
      const pair=part.slice(i-1,i+1)
      if(!terms.has(pair))terms.set(pair,0.4)
    }
  }
  const weight=[...terms.values()].reduce((sum,n)=>sum+n,0)
  return {terms,weight}
}

function evidenceProfile(text){
  const normalized=text.normalize('NFKC')
  const value=normalized.toLowerCase().replace(/\s+/g,' ').trim()
  const {terms,weight}=tokenizeTerms(value)
  const stripped=tokenizeTerms(value.replace(NEGATION_STRIP,' '))
  const varConditions=new Map()
  for(const match of normalized.matchAll(VAR_CONDITION)){
    const key=match[1].toLowerCase()
    const op=match[2].replace(/^===?/,'=').replace(/^!==/,'!=')
    const rhs=match[3].toLowerCase()
    if(!varConditions.has(key))varConditions.set(key,new Set())
    varConditions.get(key).add(`${op}${rhs}`)
  }
  return {
    value,terms,weight,strippedTerms:stripped.terms,strippedWeight:stripped.weight,varConditions,
    negative:NEGATION.test(value),
    effectDup:EFFECT_DUPLICATE.test(value),
    effectLoss:EFFECT_LOSS.test(value),
  }
}

function diceOverlap(aTerms,aWeight,bTerms,bWeight){
  if(!aWeight||!bWeight)return 0
  const shared=[...aTerms].reduce((sum,[term,weight])=>sum+Math.min(weight,bTerms.get(term)??0),0)
  return 2*shared/(aWeight+bWeight)
}

function hasConditionConflict(a,b){
  for(const [variable,aVals] of a.varConditions){
    const bVals=b.varConditions.get(variable)
    if(!bVals)continue
    if(aVals.size!==bVals.size||[...aVals].some(v=>!bVals.has(v)))return true
  }
  return false
}

function isDirectNegationConflict(a,b){
  if(a.negative===b.negative)return false
  return diceOverlap(a.strippedTerms,a.strippedWeight,b.strippedTerms,b.strippedWeight)>=0.72
}

function hasOppositeEffect(a,b){
  return (a.effectDup&&!a.effectLoss&&b.effectLoss&&!b.effectDup)||(a.effectLoss&&!a.effectDup&&b.effectDup&&!b.effectLoss)
}

function evidenceSimilarity(a,b){
  if(hasConditionConflict(a,b)||isDirectNegationConflict(a,b)||hasOppositeEffect(a,b))return -1
  return diceOverlap(a.terms,a.weight,b.terms,b.weight)
}

function findingEvidence(item){
  // Older responses can supply a cause in the title. Keep it subject to the same evidence checks.
  const fields=[item.trigger,item.mechanism||item.title,item.impact].map(evidenceProfile)
  const combined=evidenceProfile([item.title,item.trigger,item.mechanism,item.impact].filter(Boolean).join(' '))
  return {fields,combined}
}

function agreement(a,b,lineDelta=Infinity){
  const sims=a.fields.map((field,index)=>evidenceSimilarity(field,b.fields[index]))
  if(sims.some(s=>s<0))return 0
  const combined=evidenceSimilarity(a.combined,b.combined)
  if(combined<0)return 0
  const [trigger,mechanism,impact]=sims
  const avg=(trigger+mechanism+impact)/3
  // Every dimension (trigger, mechanism/cause, impact) must show genuine overlap;
  // nearby lines slightly relax the combined threshold without allowing zero-overlap fields.
  if(trigger>=0.25&&mechanism>=0.22&&impact>=0.22&&combined>=0.30)return (combined+avg)/2
  if(lineDelta<=5&&trigger>=0.20&&mechanism>=0.20&&impact>=0.20&&combined>=0.25)return (combined+avg)/2
  return 0
}

export function aggregateReviews(runs,opts={}){
  if(!Array.isArray(runs)||!runs.length)throw Error('至少需要 1 轮评审结果')
  const totalRuns=runs.length
  const threshold=opts.minConsensus??Math.floor(totalRuns/2)+1
  const runIds=runs.map((r,i)=>r.run??r.round??i+1)
  if(new Set(runIds).size!==totalRuns)throw Error('评审轮次编号重复')
  const groups=new Map()
  const filtered=[]
  const questions=new Map()
  const docs=new Set()

  for(let idx=0;idx<runs.length;idx++){
    const r=runs[idx]
    const runNo=runIds[idx]
    const readPaths=new Set((r.readPaths??[]).map(norm))
    for(const [index,item] of (r.findings??[]).entries()){
      const title=clean(item?.title)
      const location=clean(item?.location)
      const trigger=clean(item?.trigger)
      const mechanism=clean(item?.mechanism)
      const impact=clean(item?.impact)
      const suggestion=clean(item?.suggestion)
      const category=clean(item?.category||'其他')
      const severity=clean(item?.severity||'P2').toUpperCase()
      if(!title||!location||!trigger||!impact||(opts.requireMechanism&&!mechanism)){
        const reason=title&&location&&trigger&&impact?'missing_mechanism':'incomplete_evidence'
        filtered.push({run:runNo,index,title:title||'(无标题)',location,reason})
        continue
      }
      const {file,key,line}=parseLocation(location,readPaths)
      if(opts.enforceReadEvidence!==false){
        const files=[...new Set([file,...fileReferences(`${title} ${trigger} ${mechanism} ${impact}`)].filter(Boolean))]
        const bad=unverifiedFiles(files,readPaths)
        if(bad.length){
          filtered.push({run:runNo,index,title,location,reason:'unverified_file',files:bad})
          continue
        }
        if(!files.length&&!hasClauseEvidence(location,readPaths,opts.prompt)){
          filtered.push({run:runNo,index,title,location,reason:'missing_read_evidence'})
          continue
        }
      }
      if(!groups.has(key))groups.set(key,[])
      groups.get(key).push({run:runNo,index,location,line,title,category,severity,trigger,mechanism,impact,suggestion})
    }
    for(const [index,q] of (r.open_questions??[]).entries()){
      const location=clean(q?.location)
      const question=clean(typeof q==='string'?q:q?.question)
      const text=[location,question].filter(Boolean).join(' ')
      if(!text)continue
      const qKey=text.toLowerCase()
      if(!questions.has(qKey))questions.set(qKey,{text,hits:0,variants:[]})
      const entry=questions.get(qKey)
      if(!entry.variants.some(variant=>variant.run===runNo))entry.hits++
      entry.variants.push({run:runNo,index,location,question,evidence_needed:clean(q?.evidence_needed),check:clean(q?.check)})
    }
    for(const d of (r.affected_docs??[])){
      const path=norm(d)
      if(path)docs.add(path)
    }
  }

  const candidates=[]
  for(const [key,items] of groups){
    const clusters=[]
    const evidence=new Map(items.map(item=>[item,findingEvidence(item)]))
    for(const [run,batch] of Map.groupBy(items,v=>v.run)){
      // Every earlier variant must agree. Use line distance only to break an evidence tie.
      const edges=[]
      for(const item of batch)for(const cluster of clusters){
        const overlap=Math.min(...cluster.variants.map(variant=>agreement(
          evidence.get(item),
          evidence.get(variant),
          item.line&&variant.line?Math.abs(item.line-variant.line):Infinity
        )))
        if(!overlap)continue
        const delta=Math.min(...cluster.variants.map(variant=>item.line&&variant.line?Math.abs(item.line-variant.line):Infinity))
        edges.push({item,cluster,overlap,delta})
      }
      const assigned=new Set()
      for(const {item,cluster} of edges.sort((a,b)=>b.overlap-a.overlap||a.delta-b.delta)){
        if(assigned.has(item)||cluster.runs.includes(run))continue
        assigned.add(item)
        cluster.runs.push(run)
        cluster.variants.push(item)
        if((SEV_RANK[item.severity]??9)<(SEV_RANK[cluster.severity]??9))cluster.severity=item.severity
      }
      for(const item of batch)if(!assigned.has(item)){
        const {run,index,line,...fields}=item
        clusters.push({...fields,key:key+'||'+clusters.length,runs:[run],variants:[item]})
      }
    }
    candidates.push(...clusters)
  }
  const all=candidates.map(g=>({
    ...g,
    hits:g.runs.length,
    totalRuns,
    confidence:totalRuns>1&&g.runs.length>=threshold?'high':'single_run'
  })).sort((a,b)=>b.hits-a.hits||(SEV_RANK[a.severity]??9)-(SEV_RANK[b.severity]??9)||a.location.localeCompare(b.location))

  const highConfidence=all.filter(x=>x.confidence==='high')
  const singleRunNotice=all.filter(x=>x.confidence!=='high')
  const consensusRate=all.length&&totalRuns>1?highConfidence.length/all.length:null

  return {
    totalRuns,
    threshold,
    consensusRate,
    highConfidence,
    singleRunNotice,
    filtered,
    openQuestions:[...questions.values()].sort((a,b)=>b.hits-a.hits),
    affectedDocs:[...docs].sort(),
    summaries:runs.map((r,i)=>({run:runIds[i],summary:clean(r.summary)}))
  }
}

export function renderConsensusReport(result,opts={}){
  const title=opts.title||'高风险多轮共识预审报告'
  const lines=[
    `# ${title}`,
    '',
    `- 独立评审 ${result.totalRuns} 轮${result.totalRuns>1?'，至少 '+result.threshold+' 轮提及才计入共识':'，无法计算跨轮共识'}`,
    `- 跨轮共识率 ${result.consensusRate==null?'—':(result.consensusRate*100).toFixed(1)+'%'}（反复提及 ${result.highConfidence.length} 条 · 其余 ${result.singleRunNotice.length} 条 · 已拦截 ${result.filtered.length} 条）`,
    '- 频次反映评审意见的重复程度。请对照需求和改动行复核预期行为，同一误报也可能每轮都出现。',
    '- 边界声明：本报告为评审会前只读预审辅助，不替代人工评审、SAST/渗透测试或安全合规签字。',
    '',
    '## 一、多轮重复提及，优先复核',
    ''
  ]
  if(!result.highConfidence.length){
    lines.push('暂无跨轮共识。')
  } else {
    result.highConfidence.forEach((f,i)=>{
      lines.push(
        `### H${String(i+1).padStart(2,'0')} [${f.severity} · ${f.category} · ${f.hits}/${f.totalRuns} 轮命中] ${f.title}`,
        `- **位置**：\`${f.location}\``,
        `- **触发输入/场景**：${f.trigger}`,
        ...(f.mechanism?[`- **机制**：${f.mechanism}`]:[]),
        `- **可观察后果**：${f.impact}`,
        ...(f.suggestion?[`- **修复与判定**：${f.suggestion}`]:[]),
        `- **各轮位置**：${f.variants.map(v=>`第 ${v.run} 轮 \`${v.location}\``).join('、')}`,
        ''
      )
    })
  }
  lines.push('## 二、其他待复核项','')
  if(!result.singleRunNotice.length){
    lines.push('无其他待复核项。')
  } else {
    result.singleRunNotice.forEach((f,i)=>{
      lines.push(`- **N${String(i+1).padStart(2,'0')}** [${f.severity} · ${f.category} · ${f.hits}/${f.totalRuns}] \`${f.location}\` — ${f.title}：${[f.trigger,f.mechanism,f.impact].filter(Boolean).join(' → ')}`)
    })
  }
  lines.push('','## 三、待确认问题与需同步知识文档','')
  if(result.openQuestions.length){
    for(const q of result.openQuestions){
      lines.push(`- （${q.hits}/${result.totalRuns} 轮提及）${q.text}`)
      for(const [field,label] of [['evidence_needed','所缺证据'],['check','最小验证动作']]){
        for(const detail of new Set((q.variants??[]).map(v=>v[field]).filter(Boolean)))lines.push(`  - ${label}：${detail}`)
      }
    }
  } else {
    lines.push('- 待确认问题：无')
  }
  if(result.affectedDocs.length){
    lines.push('',`需同步核对的知识文档：${result.affectedDocs.map(d=>'`'+d+'`').join('、')}`)
  }
  if(result.filtered.length){
    lines.push('','## 四、证据闸门拦截记录（防废话与防幻觉）','')
    for(const f of result.filtered){
      const detail={unverified_file:`引用未读取文件 ${f.files?.join(', ')}`,missing_read_evidence:'缺少可核对的已读取文件或需求条款',missing_mechanism:'缺少因果机制',incomplete_evidence:'缺少标题、位置、触发输入或可观察后果'}[f.reason]
      lines.push(`- 第 ${f.run} 轮 · ${f.title}（${detail}，已自动剔除）`)
    }
  }
  lines.push(
    '',
    '## 评审采纳回填（会后 1 分钟填写）',
    '- 评审人 / 日期：',
    `- AI 输出条目总数：${result.highConfidence.length+result.singleRunNotice.length} ｜ 有效采纳（据此修改需求/代码/用例）：___ ｜ 误报/无关：___`,
    '- 人工补充的关键漏检（如有，建议沉淀至知识底座「常见坑」）：',
    ''
  )
  return lines.join('\n')
}

async function runSingleReview(cwd,roots,prompt,opts){
  const trace=await runHeadless(cwd,roots,`${prompt}\n\n${JSON_CONTRACT}`,{
    ...opts,judge:false,homePrefix:'kb-consensus-',timeoutMessage:'单轮评审超时',
  })
  const parsed=JSON.parse(trace.answer.trim().replace(/^```(?:json)?\s*|\s*```$/g,''))
  return {...parsed,readPaths:trace.readPaths}
}

async function main(){
  const keys=['workspace','skills','prompt','prompt-file','runs','timeout','title','out','model-patch','dsh-bin']
  const {values:v}=parseArgs({options:Object.fromEntries(keys.map(k=>[k,{type:'string'}]))})
  const runs=Number(v.runs??3),timeout=Number(v.timeout??240)
  if(!Number.isInteger(runs)||runs<1||runs>5||!Number.isInteger(timeout)||timeout<1)throw Error('runs 必须为 1~5 的整数，timeout 必须为正整数')
  const prompt=v['prompt-file']?await readFile(resolve(v['prompt-file']),'utf8'):v.prompt
  if(!prompt?.trim())throw Error('请通过 --prompt 或 --prompt-file 提供评审指令与范围')
  const cwd=await realpath(v.workspace??'.')
  const roots=v.skills==='none'?[]:await Promise.all((v.skills??join(here,'../.agents/skills')).split(',').map(x=>realpath(x.trim())))
  const opts={timeout,bin:v['dsh-bin']||'dsh',model:v['model-patch']||process.env.KB_EVAL_MODEL_PATCH}
  const results=[]
  for(let run=1;run<=runs;run++){
    console.log(`consensus-review run ${run}/${runs}...`)
    const item=await runSingleReview(cwd,roots,prompt,opts)
    results.push({run,...item})
  }
  const aggregated=aggregateReviews(results,{prompt,requireMechanism:true})
  const md=renderConsensusReport(aggregated,{title:v.title})
  const outDir=join(here,'results')
  await mkdir(outDir,{recursive:true,mode:0o700})
  const target=v.out?resolve(v.out):join(outDir,'consensus-'+new Date().toISOString().replace(/[-:.]/g,'').replace('T','-').slice(0,18)+'.md')
  await writeFile(target,md,{mode:0o600})
  console.log(target)
}

if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url))main().catch(e=>{console.error(e.message);process.exitCode=1})
