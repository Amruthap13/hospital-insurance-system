import { useState } from 'react'
import { Link, Route, Routes } from 'react-router-dom'

type HealthResponse = { status: string; database: string }

function Home() {
  const [result, setResult] = useState<HealthResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function checkHealth() {
    setError(null)
    try {
      const baseUrl = import.meta.env.VITE_API_BASE_URL ?? ''
      const response = await fetch(`${baseUrl}/api/v1/health`)
      if (!response.ok) throw new Error(`Backend returned HTTP ${response.status}`)
      setResult(await response.json() as HealthResponse)
    } catch (requestError) {
      setResult(null)
      setError(requestError instanceof Error ? requestError.message : 'Health check failed')
    }
  }

  return (
    <main className="mx-auto min-h-screen max-w-4xl px-6 py-16">
      <p className="mb-3 text-sm font-semibold uppercase tracking-widest text-blue-700">Foundation phase</p>
      <h1 className="text-4xl font-bold tracking-tight text-slate-900">Hospital and Health Insurance Management</h1>
      <p className="mt-4 max-w-2xl text-lg text-slate-600">The application foundation is running. Business portals and workflows will be added in later phases.</p>
      <section className="mt-10 rounded-2xl bg-white p-6 shadow-sm ring-1 ring-slate-200">
        <h2 className="text-xl font-semibold text-slate-900">Service connectivity</h2>
        <p className="mt-2 text-slate-600">Check the FastAPI service and its PostgreSQL connection.</p>
        <button className="mt-5 rounded-lg bg-blue-700 px-4 py-2 font-medium text-white hover:bg-blue-800" onClick={checkHealth}>Check backend health</button>
        {result && <p className="mt-4 text-green-700">Backend: {result.status}; database: {result.database}</p>}
        {error && <p className="mt-4 text-red-700">{error}</p>}
      </section>
      <nav className="mt-8"><Link className="text-blue-700 underline" to="/about">Architecture baseline</Link></nav>
    </main>
  )
}

function About() { return <main className="mx-auto max-w-4xl px-6 py-16"><h1 className="text-3xl font-bold">Architecture baseline</h1><p className="mt-4 text-slate-600">React communicates with FastAPI through the Vite development proxy. FastAPI verifies PostgreSQL connectivity through SQLAlchemy.</p><Link className="mt-6 inline-block text-blue-700 underline" to="/">Back home</Link></main> }

export default function App() { return <Routes><Route path="/" element={<Home />} /><Route path="/about" element={<About />} /></Routes> }
