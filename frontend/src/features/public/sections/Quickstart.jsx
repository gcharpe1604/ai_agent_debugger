import { useState } from 'react'
import Icon from '../../../components/Icon.jsx'
import { useCopy } from '../hooks.js'
import { Reveal } from '../parts.jsx'
import { SETUP_INSTALL, agentSnippet, envSnippet } from '../site.js'
import { tabKeys } from '../tabs.js'

// The code lines behind each span of the example, and the two spans it records: names, types and what they hold
// are those of a real export of this code.
const LINES = [['with debugger.run(', 'run'], ['client.chat.completions.create(', 'model'], ['model="gpt-4.1-mini"', 'model'], ['messages=[', 'model']]
const SPANS = [['run', 'support-question', 'Run'], ['model', 'ChatCompletion', 'Model', 'gpt-4.1-mini · token counts · input "How long do refunds take?" → output: the answer']]
const AGENT_STEP = 2

const KINDS = [[/^"/, 'lp-string'], [/^\d/, 'lp-number'], [/^[a-z]+$/, 'lp-keyword']]
const Python = ({ line }) => line.split(/(\b(?:from|import|with|as|class|def|return|lambda)\b|"[^"]*"|\b\d+(?=\]))/).map((part, index) => index % 2 ? <span key={index} className={KINDS.find(([pattern]) => pattern.test(part))[1]}>{part}</span> : part)
// `lit` is the span type whose lines are marked; pointing at a line marks its span too.
function AgentCode({ lit, setLit }) {
  return agentSnippet.split('\n').map((line, index) => {
    const type = LINES.find(([start]) => line.includes(start))?.[1], text = line.trimStart()
    return <span key={index}>{line.slice(0, line.length - text.length)}{type
      ? <span className={`lp-code-link${lit === type ? ' is-lit' : ''}`} tabIndex="0" onMouseEnter={() => setLit(type)} onMouseLeave={() => setLit(null)} onFocus={() => setLit(type)} onBlur={() => setLit(null)}><Python line={text}/></span>
      : <Python line={text}/>}{'\n'}</span>
  })
}
const Shell = ({ command }) => <><span className="lp-prompt">$ </span>{command}</>
const Env = () => envSnippet().split('\n').map(line => { const at = line.indexOf('='); return <span key={line}><span className="lp-keyword">{line.slice(0, at)}</span>{line.slice(at)}{'\n'}</span> })

const STEPS = [
  { title: 'Install the SDK', text: 'Python package from PyPI, with the extra for your library.', file: 'Terminal', code: () => SETUP_INSTALL, show: () => <Shell command={SETUP_INSTALL}/> },
  { title: 'Add your endpoint and keys', text: 'Create an account, then copy your API key from the screen after sign-up. It is shown once. The OpenAI key is your own: only the example uses it, and it is not sent to Agent Debugger.', file: '.env', code: envSnippet, show: () => <Env/> },
  { title: 'Add init()', text: 'Every call through the OpenAI library is recorded. run() groups the calls of one task.', file: 'agent.py', code: () => agentSnippet, show: props => <AgentCode {...props}/> },
  { title: 'Run it', text: 'It prints the answer. Open Tracing in the app and select the run.', file: 'Terminal', code: () => 'python agent.py', show: () => <Shell command="python agent.py"/> },
]

export default function Quickstart() {
  const [step, setStep] = useState(AGENT_STEP), [lit, setLit] = useState(null)
  const [copied, copy] = useCopy()
  const { file, code } = STEPS[step]
  return <section id="quickstart" tabIndex="-1" className="lp-section lp-light" data-theme="light" aria-labelledby="quickstart-title">
    <div className="lp-wrap">
      <div className="lp-head"><Reveal as="p" className="lp-eyebrow">quickstart</Reveal><Reveal as="h2" id="quickstart-title" className="lp-h2">Up and running in four steps.</Reveal><Reveal as="p" className="lp-sub">One call traces OpenAI, Anthropic, LangChain and LangGraph. Prompts, answers and tool data are sent by default; you can turn that off.</Reveal></div>
      <Reveal className="lp-setup">
        <div className="lp-setup-steps" role="tablist" aria-orientation="vertical" aria-label="Setup steps" onKeyDown={event => tabKeys(event, setStep)}>{STEPS.map(({ title, text }, index) => <button key={title} type="button" role="tab" aria-selected={index === step} aria-controls="setup-code" tabIndex={index === step ? 0 : -1} onClick={() => setStep(index)}>
          <span className="lp-setup-number">0{index + 1}</span><span><b>{title}</b><span>{text}</span></span>
        </button>)}</div>
        <div className="lp-code" data-theme="dark">
          <div className="lp-code-bar"><span>{file}</span><button type="button" aria-label={copied ? undefined : `Copy ${file}`} onClick={() => copy(code())}>{copied ? 'Copied' : 'Copy'}</button></div>
          {/* All four are laid out on top of each other, so the tallest sets the height for every step. */}
          <div id="setup-code" className="lp-code-stack" role="tabpanel" aria-label={file}>{STEPS.map(({ title, show }, index) => <pre key={title} className={index === step ? 'is-active' : undefined} inert={index !== step} aria-hidden={index !== step || undefined}>{show({ lit, setLit })}</pre>)}</div>
        </div>
        <div className={`lp-setup-spans${step === AGENT_STEP ? '' : ' is-off'}`} inert={step !== AGENT_STEP}>
          <p>The spans this code records</p>
          {SPANS.map(([type, name, label, holds], depth) => <button key={type} type="button" className={lit === type ? 'is-lit' : undefined} style={{ '--depth': depth }} onMouseEnter={() => setLit(type)} onMouseLeave={() => setLit(null)} onFocus={() => setLit(type)} onBlur={() => setLit(null)} onClick={() => setLit(type)}>
            <Icon name={type}/>{name} <small>{label}</small>{holds && <code>{holds}</code>}
          </button>)}
        </div>
      </Reveal>
    </div>
  </section>
}
