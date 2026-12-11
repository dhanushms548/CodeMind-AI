import { useEffect, useState } from 'react'
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Code2,
  LoaderCircle,
  Play,
  ScanSearch,
  Sparkles,
  Terminal,
} from 'lucide-react'
import {
  analyzeCode,
  correctCode,
  executeCode,
  getApiError,
  getHealth,
} from './api.js'

const STARTER_CODE = `def apply_discounts(prices, discount_percent):
    discounted = []
    for i in range(len(prices) + 1):
        new_price = prices[i] * (1 - discount_percent / 100)
        discounted.append(round(new_price, 2))
    return discounted

cart = [100, 250, 75]
final_prices = apply_discounts(cart, 20)
print("Discounted prices:", final_prices)`

const TABS = [
  { id: 'issues', label: 'Analysis', icon: ScanSearch },
  { id: 'correction', label: 'Correction', icon: Sparkles },
  { id: 'output', label: 'Output', icon: Terminal },
]

function App() {
  const [language, setLanguage] = useState('python')
  const [code, setCode] = useState(STARTER_CODE)
  const [analysis, setAnalysis] = useState(null)
  const [correction, setCorrection] = useState(null)
  const [execution, setExecution] = useState(null)
  const [activeTab, setActiveTab] = useState('issues')
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [health, setHealth] = useState(null)

  useEffect(() => {
    let active = true

    getHealth()
      .then((result) => {
        if (active) setHealth(result)
      })
      .catch(() => {
        if (active) setHealth(null)
      })

    return () => {
      active = false
    }
  }, [])

  function updateCode(value) {
    setCode(value)
    setAnalysis(null)
    setCorrection(null)
    setExecution(null)
    setNotice('')
  }

  async function handleAnalyze() {
    setBusy('analyze')
    setNotice('')
    setActiveTab('issues')
    setCorrection(null)
    setExecution(null)

    try {
      const result = await analyzeCode({
        language,
        code,
        save_submission: false,
      })
      setAnalysis(result)
      if (result.ai_message) setNotice(result.ai_message)
    } catch (error) {
      setNotice(getApiError(error))
    } finally {
      setBusy('')
    }
  }

  async function handleCorrection() {
    setBusy('correct')
    setNotice('')
    setActiveTab('correction')
    setCorrection(null)

    try {
      const result = await correctCode({
        language,
        code,
        diagnostics: analysis?.diagnostics || [],
        compiler_output: analysis?.compiler_output || '',
        detail_level: 'detailed',
        save_submission: false,
      })
      setCorrection(result)
    } catch (error) {
      setNotice(getApiError(error))
    } finally {
      setBusy('')
    }
  }

  async function handleRun(source = code, isCorrected = false) {
    setBusy('run')
    setNotice('')
    setActiveTab('output')
    setExecution(null)

    try {
      const result = await executeCode({
        language,
        code: source,
        save_submission: false,
        is_corrected_code: isCorrected,
      })
      setExecution(result)
      if (result.setup_instructions) setNotice(result.setup_instructions)
    } catch (error) {
      setNotice(getApiError(error))
    } finally {
      setBusy('')
    }
  }

  const diagnostics = analysis?.diagnostics || []
  const backendOnline = Boolean(health)

  return (
    <main className="app-shell">
      <header className="topbar">
        <a className="brand" href="/" aria-label="CodeMind AI home">
          <span className="brand-mark"><Code2 size={21} /></span>
          <span>
            <strong>CodeMind AI</strong>
            <small>Code review workspace</small>
          </span>
        </a>
        <div className={`connection ${backendOnline ? 'online' : 'offline'}`}>
          <Activity size={16} />
          <span>{backendOnline ? 'Backend connected' : 'Backend disconnected'}</span>
          {backendOnline && (
            <span className="ai-ready">
              {health.ai?.configured ? 'Gemini ready' : 'Gemini not configured'}
            </span>
          )}
        </div>
      </header>

      <section className="page-heading">
        <div>
          <p className="eyebrow">WRITE · ANALYZE · CORRECT · RUN</p>
          <h1>Code workspace</h1>
          <p className="subheading">
            Review your code, request an AI correction, and validate the result.
          </p>
        </div>
        <a className="docs-link" href="http://localhost:8001/docs" target="_blank" rel="noreferrer">
          API docs
        </a>
      </section>

      {notice && (
        <div className="notice" role="alert">
          <AlertCircle size={18} />
          <span>{notice}</span>
          <button type="button" aria-label="Dismiss message" onClick={() => setNotice('')}>
            ×
          </button>
        </div>
      )}

      <section className="workspace">
        <div className="editor-card panel">
          <div className="editor-toolbar">
            <div className="file-label"><Code2 size={16} /> main.{language === 'python' ? 'py' : language}</div>
            <label className="visually-hidden" htmlFor="language">Programming language</label>
            <select
              id="language"
              value={language}
              onChange={(event) => {
                setLanguage(event.target.value)
                setAnalysis(null)
                setCorrection(null)
                setExecution(null)
                setNotice('')
              }}
            >
              <option value="python">Python 3</option>
              <option value="java">Java</option>
              <option value="c">C</option>
            </select>
          </div>
          <label className="visually-hidden" htmlFor="source-code">Source code</label>
          <textarea
            id="source-code"
            className="code-editor"
            spellCheck="false"
            autoCapitalize="off"
            autoComplete="off"
            value={code}
            onChange={(event) => updateCode(event.target.value)}
          />
          <div className="editor-actions">
            <button type="button" className="button secondary" onClick={handleAnalyze} disabled={Boolean(busy) || !code.trim()}>
              {busy === 'analyze' ? <LoaderCircle className="spin" size={17} /> : <ScanSearch size={17} />}
              {busy === 'analyze' ? 'Analyzing…' : 'Analyze code'}
            </button>
            <button type="button" className="button primary" onClick={handleCorrection} disabled={Boolean(busy) || !code.trim()}>
              {busy === 'correct' ? <LoaderCircle className="spin" size={17} /> : <Sparkles size={17} />}
              {busy === 'correct' ? 'Generating…' : 'Correct code'}
            </button>
            <button type="button" className="button secondary" onClick={() => handleRun()} disabled={Boolean(busy) || !code.trim()}>
              {busy === 'run' ? <LoaderCircle className="spin" size={17} /> : <Play size={17} />}
              {busy === 'run' ? 'Running…' : 'Run code'}
            </button>
          </div>
        </div>

        <section className="results-card panel" aria-label="Code results">
          <div className="tabs" role="tablist" aria-label="Result panels">
            {TABS.map(({ id, label, icon: Icon }) => (
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === id}
                className={`tab ${activeTab === id ? 'active' : ''}`}
                key={id}
                onClick={() => setActiveTab(id)}
              >
                <Icon size={16} /> {label}
                {id === 'issues' && diagnostics.length > 0 && (
                  <span className="tab-count">{diagnostics.length}</span>
                )}
              </button>
            ))}
          </div>

          <div className="result-content" role="tabpanel">
            {activeTab === 'issues' && (
              <AnalysisPanel analysis={analysis} diagnostics={diagnostics} />
            )}
            {activeTab === 'correction' && (
              <CorrectionPanel
                correction={correction}
                onRun={() => handleRun(correction.corrected_code, true)}
                busy={busy}
              />
            )}
            {activeTab === 'output' && <OutputPanel execution={execution} />}
          </div>
        </section>
      </section>

      <footer className="footer">
        <span>CodeMind AI</span>
        <span>{health?.ai?.model || 'Connect the backend to check AI status'}</span>
      </footer>
    </main>
  )
}

function AnalysisPanel({ analysis, diagnostics }) {
  if (!analysis) {
    return <EmptyState title="Ready to analyze" text="Run analysis to see compiler and static-analysis diagnostics." />
  }

  return (
    <div className="result-stack">
      <div className={`summary-card ${analysis.status === 'clean' ? 'success' : 'warning'}`}>
        {analysis.status === 'clean' ? <CheckCircle2 size={18} /> : <AlertCircle size={18} />}
        <span>{analysis.summary}</span>
      </div>
      {diagnostics.length === 0 ? (
        <p className="muted">No diagnostics reported.</p>
      ) : (
        diagnostics.map((item) => (
          <article className="diagnostic" key={item.id}>
            <div className="diagnostic-heading">
              <strong>{item.title}</strong>
              <span className={`severity ${item.severity}`}>{item.severity}</span>
            </div>
            <p>{item.explanation || item.original_message}</p>
            {item.line && <small>Line {item.line}{item.column ? `, column ${item.column}` : ''}</small>}
          </article>
        ))
      )}
    </div>
  )
}

function CorrectionPanel({ correction, onRun, busy }) {
  if (!correction) {
    return <EmptyState title="AI code correction" text="Click “Correct code” to generate and validate a fix without changing your original code." />
  }

  return (
    <div className="result-stack">
      {correction.ai_message && <div className="inline-message" role="alert">{correction.ai_message}</div>}
      <div className={`summary-card ${correction.is_executable ? 'success' : 'warning'}`}>
        {correction.is_executable ? <CheckCircle2 size={18} /> : <AlertCircle size={18} />}
        <span>
          {correction.validation_status === 'valid'
            ? 'Compiler validated · ready to run'
            : correction.validation_status === 'invalid'
              ? 'Validation failed · review diagnostics'
              : 'Correction not generated'}
        </span>
      </div>
      {correction.corrected_code && (
        <>
          <pre className="code-result"><code>{correction.corrected_code}</code></pre>
          {correction.correction_explanation && (
            <div className="explanation">
              <strong>What changed</strong>
              <p>{correction.correction_explanation}</p>
              {correction.changes_summary?.length > 0 && (
                <ul>{correction.changes_summary.map((item) => <li key={item}>{item}</li>)}</ul>
              )}
            </div>
          )}
          {correction.is_executable && (
            <button type="button" className="button primary" onClick={onRun} disabled={Boolean(busy)}>
              <Play size={16} /> Run corrected code
            </button>
          )}
        </>
      )}
      {correction.validation_diagnostics?.map((item) => (
        <article className="diagnostic" key={item.id}>
          <strong>{item.title}</strong>
          <p>{item.explanation || item.original_message}</p>
        </article>
      ))}
    </div>
  )
}

function OutputPanel({ execution }) {
  if (!execution) {
    return <EmptyState title="Program output" text="Run your code to see standard output, errors, or compiler results." />
  }

  const output = [execution.compile_output, execution.stdout, execution.stderr]
    .filter(Boolean)
    .join('\n')

  return (
    <div className="result-stack">
      <div className={`summary-card ${execution.status === 'success' ? 'success' : 'warning'}`}>
        {execution.status === 'success' ? <CheckCircle2 size={18} /> : <AlertCircle size={18} />}
        <span>{execution.status.replaceAll('_', ' ')}</span>
      </div>
      <pre className="code-result"><code>{output || '(No output)'}</code></pre>
      {execution.setup_instructions && <p className="muted">{execution.setup_instructions}</p>}
    </div>
  )
}

function EmptyState({ title, text }) {
  return (
    <div className="empty-state">
      <span className="empty-icon"><Code2 size={20} /></span>
      <strong>{title}</strong>
      <p>{text}</p>
    </div>
  )
}

export default App
